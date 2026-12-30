import uuid

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from filer.models import Folder, File
from rest_framework import serializers
from rest_framework.validators import UniqueValidator

from vitrina.datasets.helpers import generate_unique_dataset_name
from vitrina.structure import VersionStatus
from vitrina.structure.models import Version as _Version, Metadata

from django.utils.translation import gettext_lazy as _
from reversion import set_user

from vitrina.catalogs.models import Catalog
from vitrina.classifiers.models import Licence, Category, Frequency
from vitrina.datasets.models import Dataset, DatasetStructure
from vitrina.datasets.services import sync_dataset_status
from vitrina.helpers import get_current_domain, validate_file, get_file_extension
from vitrina.resources.models import DatasetDistribution, Format
from vitrina.statistics.models import ModelDownloadStats
from vitrina.tasks.models import Task


class LicenceSerializer(serializers.ModelSerializer):
    description = serializers.CharField(required=False, allow_blank=True, label="")
    id = serializers.CharField(
        required=False,
        allow_blank=True,
        label="",
        source="identifier",
    )
    title = serializers.CharField(required=False, allow_blank=True, label="")

    class Meta:
        model = Licence
        fields = ["description", "id", "title"]


class CatalogSerializer(serializers.ModelSerializer):
    description = serializers.CharField(required=False, allow_blank=True, label="")
    id = serializers.CharField(
        required=False,
        allow_blank=True,
        label="",
        source="identifier",
    )
    licence = LicenceSerializer(read_only=True, label="")
    title = serializers.CharField(required=False, allow_blank=True, label="")

    class Meta:
        model = Catalog
        fields = ["description", "id", "licence", "title"]


class CategorySerializer(serializers.ModelSerializer):
    description = serializers.CharField(required=False, allow_blank=True, label="")
    id = serializers.CharField(required=False, allow_blank=True, label="")
    title = serializers.CharField(required=False, allow_blank=True, label="")

    class Meta:
        model = Category
        fields = ["description", "id", "title"]


class DatasetSerializer(serializers.ModelSerializer):
    created = serializers.DateTimeField(required=False, label="")
    id = serializers.CharField(required=False, allow_blank=True, label="")
    origin = serializers.CharField(required=False, allow_blank=True, label="")
    internalId = serializers.CharField(
        required=False,
        allow_blank=True,
        label="",
        source="internal_id",
        validators=[
            UniqueValidator(Dataset.objects.all()),
        ],
    )
    title = serializers.CharField(
        required=False,
        allow_blank=True,
        label="",
        help_text="dct:title - Title (required)",
    )
    description = serializers.CharField(
        required=False,
        allow_blank=True,
        label="",
        help_text="dct:description - Description (required)",
    )
    modified = serializers.DateTimeField(
        required=False, label="", help_text="dct:modified - Update / modification date"
    )
    temporalCoverage = serializers.CharField(
        required=False,
        allow_blank=True,
        label="",
        help_text="dct:temporal - Temporal coverage of dataset data",
        source="temporal_coverage",
    )
    language = serializers.ListField(
        required=False,
        child=serializers.CharField(),
        source="language_array",
        help_text="dct:language - Language",
    )
    publisher = serializers.CharField(
        required=False,
        allow_blank=True,
        label="",
        help_text="dct:publisher - Publisher",
    )
    spatial = serializers.CharField(
        required=False,
        source="spatial_coverage",
        allow_blank=True,
        label="",
        help_text="dct:spatial - Spatial information",
    )
    periodicity = serializers.CharField(
        source="frequency.title",
        required=False,
        allow_blank=True,
        label="",
        help_text="Periodicity",
    )
    contactPoint = serializers.CharField(
        required=False,
        allow_blank=True,
        label="",
        help_text="dcat:contactPoint - Contact information",
    )
    keyword = serializers.ListField(
        required=False,
        child=serializers.CharField(),
        source="tag_name_array",
        help_text="dcat:keyword - Keywords",
    )
    landingPage = serializers.SerializerMethodField(
        required=False,
        label="",
        help_text="dcat:landingPage - Landing page of dataset",
    )
    theme = serializers.ListField(
        child=serializers.CharField(),
        source="category_titles",
        required=False,
        label="",
        help_text="dcat:theme - Category of the dataset",
    )
    organization_id = serializers.SerializerMethodField()
    organization_title = serializers.SerializerMethodField()

    class Meta:
        model = Dataset
        fields = (
            "created",
            "id",
            "internalId",
            "origin",
            "title",
            "description",
            "modified",
            "temporalCoverage",
            "language",
            "publisher",
            "spatial",
            "periodicity",
            "contactPoint",
            "keyword",
            "landingPage",
            "theme",
            "organization_id",
            "organization_title",
        )

    def get_landingPage(self, obj):
        landing_page = ""
        request = self.context.get("request")
        if request:
            domain = get_current_domain(request)
            landing_page = f"{domain}{obj.get_absolute_url()}"
        return landing_page

    def get_organization_id(self, obj):
        if obj.organization:
            return obj.organization.id
        return None

    def get_organization_title(self, obj):
        if obj.organization:
            return obj.organization.title
        elif obj.creator_text:
            return obj.creator_text
        return None


class PostDatasetSerializer(DatasetSerializer):
    title = serializers.CharField(allow_blank=True, label="", help_text="dct:title - Title (required)")
    description = serializers.CharField(
        allow_blank=True, label="", help_text="dct:description - Description (required)"
    )
    published = serializers.BooleanField(required=False, label="", source="is_public")
    landingPage = serializers.CharField(
        required=False,
        label="",
        allow_blank=True,
        help_text="dcat:landingPage - Landing page of dataset",
    )

    class Meta(DatasetSerializer.Meta):
        fields = (
            "internalId",
            "published",
            "title",
            "description",
            "temporalCoverage",
            "language",
            "publisher",
            "spatial",
            "periodicity",
            "contactPoint",
            "keyword",
            "landingPage",
            "theme",
        )

    @transaction.atomic
    def create(self, validated_data):
        languages = validated_data.pop("language_array", [])
        periodicity = validated_data.pop("frequency", None)
        keywords = validated_data.pop("tag_name_array", [])
        theme = validated_data.pop("category_titles", [])

        # these fields are not saved in the old code
        validated_data.pop("publisher", None)
        validated_data.pop("contactPoint", None)
        validated_data.pop("landingPage", None)

        instance = super().create(validated_data)
        instance.origin = Dataset.API_ORIGIN
        instance.organization = self.context.get("organization")
        if instance.access_rights is None:
            instance.access_rights = Dataset.PUBLIC
        instance.language = " ".join(languages) or None
        if periodicity:
            frequency = Frequency.objects.filter(title=periodicity["title"]).first()
            if frequency:
                instance.frequency = frequency
        if theme:
            categories = list(Category.objects.filter(title__in=theme))
            instance.category.add(*categories)
            instance.tags.add(*keywords)

        draft_metadata_version = _Version.objects.create(
            dataset=instance,
            version=1,
            status=VersionStatus.DRAFT,
        )
        dataset_name = generate_unique_dataset_name(instance.organization, instance)
        Metadata.objects.create(
            uuid=str(uuid.uuid4()),
            dataset=instance,
            content_type=ContentType.objects.get_for_model(instance),
            object_id=instance.pk,
            name=dataset_name,
            title=instance.title,
            description=instance.description,
            prepare_ast={},
            version=1,
            metadata_version=draft_metadata_version,
        )

        instance.save()
        set_user(self.context.get("user"))
        return instance


class PatchDatasetSerializer(PostDatasetSerializer):
    title = serializers.CharField(required=False, allow_blank=True, label="", help_text="dct:title - Title")
    description = serializers.CharField(
        required=False,
        allow_blank=True,
        label="",
        help_text="dct:description - Description",
    )

    def update(self, instance, validated_data):
        languages = validated_data.pop("language_array", [])
        periodicity = validated_data.pop("frequency", None)
        keywords = validated_data.pop("tag_name_array", [])
        theme = validated_data.pop("category_titles", [])

        # these fields are not saved in the old code
        validated_data.pop("publisher", None)
        validated_data.pop("contactPoint", None)
        validated_data.pop("landingPage", None)

        instance = super().update(instance, validated_data)
        if languages:
            instance.language = " ".join(languages)
        if periodicity and Frequency.objects.filter(title=periodicity["title"]).exists():
            instance.frequency = Frequency.objects.filter(title=periodicity["title"]).first()
        if theme and Category.objects.filter(title__in=theme).exists():
            instance.category.clear()
            for category in Category.objects.filter(title__in=theme):
                instance.category.add(category)
        if keywords:
            instance.tags.all().delete()
            for tag in keywords:
                instance.tags.add(tag)
        instance.save()
        set_user(self.context.get("user"))
        return instance


class DatasetDistributionSerializer(serializers.ModelSerializer):
    description = serializers.CharField(required=False, allow_blank=True, label="")
    file = serializers.CharField(required=False, label="", allow_blank=True, source="filename_without_path")
    id = serializers.IntegerField(required=False, label="")
    issued = serializers.CharField(required=False, allow_blank=True, label="")
    municipality = serializers.CharField(required=False, allow_blank=True, label="")
    periodEnd = serializers.DateField(required=False, label="", source="period_end")
    periodStart = serializers.DateField(required=False, label="", source="period_start")
    region = serializers.CharField(required=False, allow_blank=True, label="")
    title = serializers.CharField(required=False, allow_blank=True, label="")
    type = serializers.CharField(required=False, allow_blank=True, label="")
    url = serializers.SerializerMethodField(required=False, label="")
    version = serializers.IntegerField(required=False, label="", source="distribution_version")
    geo_location = serializers.CharField(required=False, allow_blank=True, label="")
    data_last_updated = serializers.DateTimeField(required=False, label="", read_only=True)

    class Meta:
        model = DatasetDistribution
        fields = (
            "description",
            "file",
            "id",
            "issued",
            "municipality",
            "periodEnd",
            "periodStart",
            "region",
            "geo_location",
            "title",
            "type",
            "url",
            "version",
            "upload_to_storage",
            "data_last_updated",
        )

    def get_url(self, obj):
        if obj.type == "URL":
            return obj.download_url
        else:
            dataset_url = ""
            request = self.context.get("request")
            if request:
                domain = get_current_domain(request)
                dataset_url = f"{domain}{obj.dataset.get_absolute_url()}"
            return dataset_url


class UploadToStorageSerializer(DatasetDistributionSerializer):
    organization_id = serializers.SerializerMethodField()
    dataset_id = serializers.SerializerMethodField()
    update_interval = serializers.SerializerMethodField()

    class Meta(DatasetDistributionSerializer.Meta):
        fields = DatasetDistributionSerializer.Meta.fields + (
            "organization_id",
            "dataset_id",
            "update_interval",
        )

    def get_organization_id(self, obj):
        if obj.dataset.organization:
            return obj.dataset.organization.id
        return None

    def get_dataset_id(self, obj):
        return obj.dataset.id

    def get_update_interval(self, obj):
        return obj.dataset.frequency.hours


class TaskSerializer(serializers.ModelSerializer):
    title = serializers.CharField(required=True)
    created = serializers.DateTimeField(read_only=True)
    user = serializers.PrimaryKeyRelatedField(read_only=True)
    organization = serializers.PrimaryKeyRelatedField(read_only=True)
    comment_object = serializers.PrimaryKeyRelatedField(read_only=True)
    status = serializers.ChoiceField(choices=Task.STATUSES, default=Task.CREATED)
    type = serializers.ChoiceField(choices=Task.TYPES, default=Task.COMMENT)
    role = serializers.ChoiceField(choices=Task.ROLES, required=False)
    comment = serializers.CharField(required=False, allow_blank=True)
    due_date = serializers.DateTimeField(required=False)
    assigned = serializers.DateTimeField(read_only=True)
    completed = serializers.DateTimeField(read_only=True)
    description = serializers.CharField(required=False, allow_blank=True)

    class Meta:
        model = Task
        fields = [
            "title",
            "created",
            "user",
            "organization",
            "comment_object",
            "status",
            "type",
            "role",
            "comment",
            "due_date",
            "assigned",
            "completed",
            "description",
            "content_object",
        ]


class PostDatasetDistributionSerializer(DatasetDistributionSerializer):
    title = serializers.CharField(required=True, allow_blank=True, label="")
    url = serializers.CharField(required=False, allow_blank=True, label="")
    file = serializers.FileField(required=False, label="", allow_empty_file=False)
    overwrite = serializers.BooleanField(required=False, label="")

    class Meta(DatasetDistributionSerializer.Meta):
        fields = [
            "description",
            "file",
            "issued",
            "municipality",
            "overwrite",
            "periodEnd",
            "periodStart",
            "region",
            "title",
            "url",
            "version",
        ]

    def validate(self, data):
        file = data.get("file")
        url = data.get("url")
        if file:
            try:
                validate_file(file)
            except ValidationError as e:
                raise serializers.ValidationError({"file": e})
        if not file and not url:
            raise serializers.ValidationError(
                {
                    "file": _("file' arba 'url' laukui turi būti priskirta reikšmė"),
                    "url": _("file' arba 'url' laukui turi būti priskirta reikšmė"),
                }
            )
        if file and url:
            raise serializers.ValidationError(
                {
                    "file": _("Reikšmė turi būti priskirta 'file' arba 'url' laukui, bet ne abiems"),
                    "url": _("Reikšmė turi būti priskirta 'file' arba 'url' laukui, bet ne abiems"),
                }
            )
        return data

    def overwrite_file(self, validated_data):
        return validated_data.pop("overwrite", False)

    def create(self, validated_data):
        issued = validated_data.get("issued", None)
        file = validated_data.pop("file", None)
        region = validated_data.pop("region", None)
        municipality = validated_data.pop("municipality", None)
        url = validated_data.pop("url", None)
        overwrite = self.overwrite_file(validated_data)

        dataset = self.context.get("dataset")
        validated_data.update({"dataset": dataset})

        # if overwrite True, try to look for existing distribution
        upload_to = DatasetDistribution.UPLOAD_TO
        upload_folder = None
        folders = upload_to.split("/")
        for folder_name in folders:
            upload_folder, created = Folder.objects.get_or_create(name=folder_name, parent=upload_folder)

        if (
            overwrite
            and file
            and dataset.datasetdistribution_set.filter(
                file__folder=upload_folder,
                file__original_filename=file.name,
            )
        ):
            instance = dataset.datasetdistribution_set.filter(
                file__folder=upload_folder,
                file__original_filename=file.name,
            ).first()
            instance = super().update(instance, validated_data)
        else:
            # did not find, initialize a new one
            instance = super().create(validated_data)

        if region and not municipality:
            instance.geo_location = region
        elif not region and municipality:
            instance.geo_location = municipality
        elif region and municipality:
            instance.geo_location = f"{region} {municipality}"
        if file:
            instance.file = File.objects.create(file=file, original_filename=file.name, folder=upload_folder)
            instance.type = "FILE"
            extension = get_file_extension(file.name)
            if frm := Format.objects.filter(extension__iexact=extension).first():
                instance.format = frm
        elif url:
            instance.type = "URL"
            instance.download_url = url
        if not issued:
            instance.issued = timezone.now()
        instance.save()
        sync_dataset_status(dataset)
        return instance


class PutDatasetDistributionSerializer(PostDatasetDistributionSerializer):
    class Meta(PostDatasetDistributionSerializer.Meta):
        fields = [
            "description",
            "file",
            "issued",
            "municipality",
            "periodEnd",
            "periodStart",
            "region",
            "title",
            "url",
            "version",
        ]

    def overwrite_file(self, validated_data):
        return True


class PatchDatasetDistributionSerializer(DatasetDistributionSerializer):
    title = serializers.CharField(required=False, allow_blank=True, label="")
    url = serializers.CharField(required=False, allow_blank=True, label="")
    file = serializers.FileField(required=False, label="", allow_empty_file=False)

    class Meta(DatasetSerializer.Meta):
        fields = [
            "description",
            "file",
            "issued",
            "municipality",
            "periodEnd",
            "periodStart",
            "region",
            "title",
            "url",
        ]

    def validate(self, data):
        file = data.get("file")
        url = data.get("url")
        if file:
            try:
                validate_file(file)
            except ValidationError as e:
                raise serializers.ValidationError({"file": e.messages})
        if file and url:
            raise serializers.ValidationError(
                {
                    "file": _("Reikšmė turi būti priskirta 'file' arba 'url' laukui, bet ne abiems"),
                    "url": _("Reikšmė turi būti priskirta 'file' arba 'url' laukui, bet ne abiems"),
                }
            )
        return data

    def update(self, instance, validated_data):
        file = validated_data.pop("file", None)
        region = validated_data.pop("region", None)
        municipality = validated_data.pop("municipality", None)
        url = validated_data.pop("url", None)

        instance = super().update(instance, validated_data)
        if region and not municipality:
            instance.geo_location = region
        elif not region and municipality:
            instance.geo_location = municipality
        elif region and municipality:
            instance.geo_location = f"{region} {municipality}"
        if file:
            upload_to = DatasetDistribution.UPLOAD_TO
            upload_folder = None
            folders = upload_to.split("/")
            for folder_name in folders:
                upload_folder, created = Folder.objects.get_or_create(name=folder_name, parent=upload_folder)
            instance.file = File.objects.create(file=file, original_filename=file.name, folder=upload_folder)
            instance.type = "FILE"
            instance.download_url = None
            extension = get_file_extension(file.name)
            if frm := Format.objects.filter(extension__iexact=extension).first():
                instance.format = frm
        elif url:
            instance.type = "URL"
            instance.download_url = url
            instance.file = None
        instance.save()
        return instance


class DatasetStructureSerializer(serializers.ModelSerializer):
    created = serializers.DateTimeField(required=False, label="")
    id = serializers.IntegerField(required=False, label="")
    size = serializers.IntegerField(required=False, label="file_size")
    title = serializers.CharField(required=False, allow_blank=True, label="")
    filename = serializers.CharField(required=False, allow_blank=True, label="", source="filename_without_path")

    class Meta:
        model = DatasetStructure
        fields = [
            "created",
            "filename",
            "id",
            "size",
            "title",
        ]


class PostDatasetStructureSerializer(serializers.ModelSerializer):
    title = serializers.CharField(allow_blank=True, label="")
    file = serializers.FileField(label="", allow_empty_file=False)

    class Meta:
        model = DatasetStructure
        fields = ["file", "title"]

    def validate(self, data):
        file = data.get("file")
        if file:
            try:
                validate_file(file)
            except ValidationError as e:
                raise serializers.ValidationError({"file": e.messages})
        return data

    def create(self, validated_data):
        file = validated_data.pop("file", None)
        dataset = self.context.get("dataset")
        validated_data.update({"dataset": dataset})
        instance = super().create(validated_data)
        if file:
            upload_to = DatasetStructure.UPLOAD_TO
            upload_folder = None
            folders = upload_to.split("/")
            for folder_name in folders:
                upload_folder, created = Folder.objects.get_or_create(name=folder_name, parent=upload_folder)
            instance.file = File.objects.create(file=file, original_filename=file.name, folder=upload_folder)
            instance.save()
            dataset.current_structure = instance
            dataset.save()
        return instance


class ModelDownloadStatsSerializer(serializers.Serializer):
    source = serializers.CharField(required=True, allow_blank=False, label="")
    model = serializers.CharField(required=True, allow_blank=False, label="")
    format = serializers.CharField(required=True, allow_blank=False, label="", source="model_format")
    time = serializers.DateTimeField(required=True, allow_null=False, label="", source="created")
    requests = serializers.IntegerField(required=True, allow_null=False, label="", source="model_requests")
    objects = serializers.IntegerField(required=True, allow_null=False, label="", source="model_objects")

    def create(self, validated_data):
        return ModelDownloadStats(id=None, **validated_data)

    def validate(self, data):
        if hasattr(self, "initial_data"):
            extra_fields = set(self.initial_data.keys()) - set(self.fields.keys())
            if extra_fields:
                raise ValidationError("Extra fields %s in payload" % extra_fields)
        return data
