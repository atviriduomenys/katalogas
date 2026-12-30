from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.db.models import QuerySet
from django.db.utils import IntegrityError
from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest
from django.http import HttpResponse
from django.http import JsonResponse
from django.templatetags.static import static
from django.utils import timezone
from django.views.decorators.http import require_safe
from django.apps import apps
from drf_yasg import openapi
from drf_yasg.generators import OpenAPISchemaGenerator
from drf_yasg.renderers import _SpecRenderer
from drf_yasg.utils import swagger_auto_schema
from drf_yasg.views import get_schema_view
from rest_framework import status, permissions, exceptions
from rest_framework.generics import get_object_or_404
from rest_framework.mixins import (
    ListModelMixin,
    DestroyModelMixin,
    CreateModelMixin,
    UpdateModelMixin,
)
from rest_framework.parsers import JSONParser
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet, ModelViewSet
from reversion import set_user

from vitrina.api.helpers import edp_feed_response
from vitrina.api.mixins import DatasetAccessMixin
from vitrina.api.models import ApiDescription
from vitrina.api.permissions import APIKeyPermission, HasStatsPostPermission
from vitrina.api.serializers import (
    CatalogSerializer,
    CategorySerializer,
    DatasetDistributionSerializer,
    DatasetSerializer,
    DatasetStructureSerializer,
    LicenceSerializer,
    ModelDownloadStatsSerializer,
    PatchDatasetDistributionSerializer,
    PatchDatasetSerializer,
    PostDatasetDistributionSerializer,
    PostDatasetSerializer,
    PostDatasetStructureSerializer,
    PutDatasetDistributionSerializer,
    TaskSerializer,
    UploadToStorageSerializer,
)
from vitrina.catalogs.models import Catalog
from vitrina.classifiers.models import Category, Licence
from vitrina.datasets.models import Dataset, DatasetStructure
from vitrina.datasets.services import sync_dataset_status
from vitrina.orgs.models import Organization
from vitrina.projects.models import Project
from vitrina.projects.services import get_projects
from vitrina.resources.models import DatasetDistribution
from vitrina.statistics.models import ModelDownloadStats
from vitrina.structure.models import Metadata
from vitrina.structure.services import (
    _resource_models_to_tabular,
    create_or_get_uapi_format,
)
from vitrina.tasks.models import Task

CATALOG_TAG = "Catalogs"
CATEGORY_TAG = "Categories"
LICENCE_TAG = "Licences"
API_V1_TAG = "api-v-1-datasets"
RETRIEVING_DATA_TAG = "1. Retrieving data"
ADDING_DATA_TAG = "2. Adding data"
REMOVING_DATA_TAG = "3. Removing data"
UPDATING_DATA_TAG = "4. Updating data"


class PartnerOpenAPISchemaGenerator(OpenAPISchemaGenerator):
    def get_schema(self, request=None, public=False):
        schema = super().get_schema(request, public)
        schema["info"]["x-logo"] = {"url": static("img/apix.png")}
        schema["tags"] = [
            {"name": CATALOG_TAG, "description": "Retrieving available catalogs"},
            {"name": CATEGORY_TAG, "description": "Retrieving available categories"},
            {"name": LICENCE_TAG, "description": "Retrieving available licences"},
            {
                "name": API_V1_TAG,
                "description": "Operations pertaining to datasets and their distributions",
            },
            {"name": RETRIEVING_DATA_TAG},
            {"name": ADDING_DATA_TAG},
            {"name": REMOVING_DATA_TAG},
            {"name": UPDATING_DATA_TAG},
        ]
        return schema


SchemaView = get_schema_view(
    info=openapi.Info(
        title="",
        default_version="",
    )
)


class PartnerApiView(SchemaView):
    url = None
    patterns = None
    urlconf = None
    public = True
    generator_class = PartnerOpenAPISchemaGenerator
    permission_classes = [permissions.AllowAny]

    def get(self, request, version="", format=None):
        version = request.version or version or ""

        title = description = default_version = ""
        if ApiDescription.objects.filter(identifier="partner"):
            api_description = ApiDescription.objects.filter(identifier="partner").first()
            title = api_description.title
            description = api_description.desription_html
            default_version = api_description.api_version

        info = openapi.Info(title=title, default_version=default_version, description=description)

        if isinstance(request.accepted_renderer, _SpecRenderer):
            generator = self.generator_class(info, version, self.url, self.patterns, self.urlconf)
        else:
            generator = self.generator_class(info, version, self.url, patterns=[])

        schema = generator.get_schema(request, self.public)
        if schema is None:
            raise exceptions.PermissionDenied()
        return Response(schema)


HEADER_PARAM = openapi.Parameter(
    "Authorization",
    in_=openapi.IN_HEADER,
    required=True,
    default="ApiKey MY_KEY",
    type=openapi.TYPE_STRING,
)
INTERNAL_ID = openapi.Parameter("internalId", in_=openapi.IN_PATH, type=openapi.TYPE_STRING)
DATASET_ID = openapi.Parameter("datasetId", in_=openapi.IN_PATH, type=openapi.TYPE_INTEGER)
DISTRIBUTION_ID = openapi.Parameter("distributionId", in_=openapi.IN_PATH, type=openapi.TYPE_INTEGER)
STRUCTURE_ID = openapi.Parameter("structureId", in_=openapi.IN_PATH, type=openapi.TYPE_INTEGER)


class CatalogViewSet(ListModelMixin, GenericViewSet):
    serializer_class = CatalogSerializer
    queryset = Catalog.objects.all()
    permission_classes = (APIKeyPermission,)

    @swagger_auto_schema(
        operation_summary="Retrieve a list of available catalogs",
        operation_description="List of catalogs",
        manual_parameters=[HEADER_PARAM],
        tags=[CATALOG_TAG],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)


class CategoryViewSet(ListModelMixin, GenericViewSet):
    serializer_class = CategorySerializer
    queryset = Category.objects.all()
    permission_classes = (APIKeyPermission,)

    @swagger_auto_schema(
        operation_summary="Retrieve all available categories",
        operation_description="All the categories",
        manual_parameters=[HEADER_PARAM],
        tags=[CATEGORY_TAG],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)


class LicenceViewSet(ListModelMixin, GenericViewSet):
    serializer_class = LicenceSerializer
    queryset = Licence.objects.all()
    permission_classes = (APIKeyPermission,)

    @swagger_auto_schema(
        operation_summary="Retrieve a list of available licences",
        operation_description="All the licences",
        manual_parameters=[HEADER_PARAM],
        tags=[LICENCE_TAG],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)


class DatasetViewSet(DatasetAccessMixin, ModelViewSet):
    serializer_class = DatasetSerializer
    permission_classes = (APIKeyPermission,)
    lookup_url_kwarg = "datasetId"
    organization = None
    user = None
    publisher = None
    organization_role = None

    def get_queryset(self) -> QuerySet[Dataset]:
        if not self.organization:
            return Dataset.objects.none()
        queryset = Dataset.objects.filter(organization=self.organization, deleted__isnull=True)
        return self._filter_queryset_by_access(queryset)

    def get_object(self) -> Dataset:
        dataset_id = self.kwargs.get("datasetId")
        dataset = get_object_or_404(self.get_queryset(), pk=dataset_id)
        return dataset

    @swagger_auto_schema(
        operation_summary="List all datasets",
        manual_parameters=[HEADER_PARAM],
        tags=[RETRIEVING_DATA_TAG],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Get a single dataset",
        manual_parameters=[HEADER_PARAM, DATASET_ID],
        tags=[RETRIEVING_DATA_TAG],
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Create a dataset",
        manual_parameters=[HEADER_PARAM],
        tags=[ADDING_DATA_TAG],
        request_body=PostDatasetSerializer,
        responses={status.HTTP_200_OK: DatasetSerializer()},
    )
    def create(self, request, *args, **kwargs):
        serializer = PostDatasetSerializer(
            data=request.data,
            context={"organization": self.organization, "user": self.user},
        )
        serializer.is_valid(raise_exception=True)
        instance = serializer.save()
        serializer = DatasetSerializer(instance, context={"request": request})
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_200_OK, headers=headers)

    @swagger_auto_schema(
        operation_summary="Update dataset by ID",
        manual_parameters=[HEADER_PARAM, DATASET_ID],
        tags=[UPDATING_DATA_TAG],
        request_body=PatchDatasetSerializer,
        responses={status.HTTP_200_OK: DatasetSerializer()},
    )
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        if self._is_restricted_information_system(instance):
            raise PermissionDenied()
        serializer = PatchDatasetSerializer(instance, data=request.data, context={"user": self.user}, partial=True)
        serializer.is_valid(raise_exception=True)
        updated_instance = serializer.save()
        serializer = DatasetSerializer(updated_instance, context={"request": request})
        return Response(serializer.data)

    @swagger_auto_schema(
        operation_summary="Remove a dataset",
        manual_parameters=[HEADER_PARAM, DATASET_ID],
        tags=[REMOVING_DATA_TAG],
    )
    def destroy(self, request, *args, **kwargs):
        instance = self.get_object()
        if self._is_restricted_information_system(instance):
            raise PermissionDenied()
        instance.deleted = True
        instance.deleted_on = timezone.now()

        # free up internal_id and slug
        instance.internal_id = None
        instance.slug = None

        instance.save()
        set_user(self.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class InternalDatasetViewSet(DatasetViewSet):
    def get_object(self) -> Dataset:
        internal_id = self.kwargs.get("internalId")
        return get_object_or_404(self.get_queryset(), internal_id=internal_id)

    @swagger_auto_schema(
        operation_summary="Get a single dataset",
        operation_id="datasets_read_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID],
        tags=[RETRIEVING_DATA_TAG],
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Update dataset by ID",
        operation_id="datasets_partial_update_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID],
        tags=[UPDATING_DATA_TAG],
        request_body=PatchDatasetSerializer,
        responses={status.HTTP_200_OK: DatasetSerializer()},
    )
    def partial_update(self, request, *args, **kwargs):
        return super().partial_update(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Remove a dataset",
        operation_id="datasets_delete_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID],
        tags=[REMOVING_DATA_TAG],
    )
    def destroy(self, request, *args, **kwargs):
        return super().destroy(request, *args, **kwargs)


class DatasetDistributionViewSet(DatasetAccessMixin, ModelViewSet):
    serializer_class = DatasetDistributionSerializer
    permission_classes = (APIKeyPermission,)
    parser_classes = [MultiPartParser, JSONParser]
    lookup_url_kwarg = "distributionId"

    def get_queryset(self) -> QuerySet[Dataset]:
        dataset = self.get_dataset()
        queryset = DatasetDistribution.objects.filter(dataset=dataset)
        return queryset

    def get_dataset(self) -> Dataset:
        dataset = get_object_or_404(Dataset, pk=self.kwargs.get("datasetId"), deleted__isnull=True)
        self._check_dataset_access(dataset)
        return dataset

    @swagger_auto_schema(
        operation_summary="Get all dataset distributions",
        manual_parameters=[HEADER_PARAM, DATASET_ID],
        tags=[RETRIEVING_DATA_TAG],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Get a single dataset distribution",
        manual_parameters=[HEADER_PARAM, DATASET_ID, DISTRIBUTION_ID],
        tags=[RETRIEVING_DATA_TAG],
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Update dataset distribution by ID",
        manual_parameters=[HEADER_PARAM, DATASET_ID, DISTRIBUTION_ID],
        tags=[UPDATING_DATA_TAG],
        request_body=PatchDatasetDistributionSerializer,
        responses={status.HTTP_200_OK: DatasetDistributionSerializer()},
    )
    def partial_update(self, request, *args, **kwargs):
        instance = self.get_object()
        if self._is_restricted_information_system(instance.dataset):
            raise PermissionDenied()
        serializer = PatchDatasetDistributionSerializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updated_instance = serializer.save()
        serializer = DatasetDistributionSerializer(updated_instance, context={"request": request})
        return Response(serializer.data)

    @swagger_auto_schema(
        operation_summary="Add a new dataset distribution",
        manual_parameters=[HEADER_PARAM, DATASET_ID],
        tags=[ADDING_DATA_TAG],
        request_body=PostDatasetDistributionSerializer,
        responses={status.HTTP_200_OK: DatasetDistributionSerializer()},
    )
    def create(self, request, *args, **kwargs):
        if self._is_restricted_information_system(self.get_dataset()):
            raise PermissionDenied()
        serializer = PostDatasetDistributionSerializer(data=request.data, context={"dataset": self.get_dataset()})
        serializer.is_valid(raise_exception=True)
        instance = serializer.save()
        serializer = DatasetDistributionSerializer(instance, context={"request": request})
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_200_OK, headers=headers)

    @swagger_auto_schema(
        operation_summary="Add a new dataset distribution",
        manual_parameters=[HEADER_PARAM, DATASET_ID],
        tags=[ADDING_DATA_TAG],
        request_body=PutDatasetDistributionSerializer,
        responses={status.HTTP_200_OK: DatasetDistributionSerializer()},
    )
    def create_with_put(self, request, *args, **kwargs):
        if self._is_restricted_information_system(self.get_dataset()):
            raise PermissionDenied()
        serializer = PutDatasetDistributionSerializer(data=request.data, context={"dataset": self.get_dataset()})
        serializer.is_valid(raise_exception=True)
        instance = serializer.save()
        serializer = DatasetDistributionSerializer(instance, context={"request": request})
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_200_OK, headers=headers)

    @swagger_auto_schema(
        operation_summary="Remove a dataset distribution",
        manual_parameters=[HEADER_PARAM, DATASET_ID, DISTRIBUTION_ID],
        tags=[REMOVING_DATA_TAG],
    )
    def destroy(self, request, *args, **kwargs):
        if self._is_restricted_information_system(self.get_dataset()):
            raise PermissionDenied()
        return super().destroy(request, *args, **kwargs)

    def perform_destroy(self, instance: DatasetDistribution) -> None:
        super().perform_destroy(instance)
        sync_dataset_status(instance.dataset)


class InternalDatasetDistributionViewSet(DatasetDistributionViewSet):
    organization = None

    def get_dataset(self) -> Dataset:
        dataset = get_object_or_404(
            Dataset, organization=self.organization, internal_id=self.kwargs.get("internalId"), deleted__isnull=True
        )
        self._check_dataset_access(dataset)
        return dataset

    @swagger_auto_schema(
        operation_summary="Get all dataset distributions",
        operation_id="datasets_distributions_list_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID],
        tags=[RETRIEVING_DATA_TAG],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Get a single dataset distribution",
        operation_id="datasets_distributions_read_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID, DISTRIBUTION_ID],
        tags=[RETRIEVING_DATA_TAG],
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Add a new dataset distribution",
        operation_id="datasets_distributions_create_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID],
        tags=[ADDING_DATA_TAG],
        request_body=PostDatasetDistributionSerializer,
        responses={status.HTTP_200_OK: DatasetDistributionSerializer()},
    )
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Add a new dataset distribution",
        operation_id="datasets_distributions_create_put_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID],
        tags=[ADDING_DATA_TAG],
        request_body=PutDatasetDistributionSerializer,
        responses={status.HTTP_200_OK: DatasetDistributionSerializer()},
    )
    def create_with_put(self, request, *args, **kwargs):
        return super().create_with_put(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Update dataset distribution by ID",
        operation_id="datasets_distributions_partial_update_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID, DISTRIBUTION_ID],
        tags=[UPDATING_DATA_TAG],
        request_body=PatchDatasetDistributionSerializer,
        responses={status.HTTP_200_OK: DatasetDistributionSerializer()},
    )
    def partial_update(self, request, *args, **kwargs):
        return super().partial_update(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Remove a dataset distribution",
        operation_id="datasets_distributions_delete_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID, DISTRIBUTION_ID],
        tags=[REMOVING_DATA_TAG],
    )
    def destroy(self, request, *args, **kwargs):
        return super().destroy(request, *args, **kwargs)


class UploadToStorageViewSet(ModelViewSet):
    serializer_class = UploadToStorageSerializer
    permission_classes = (APIKeyPermission,)
    queryset = DatasetDistribution.objects.filter(upload_to_storage=True).exclude(
        download_url__icontains="get.data.gov.lt"
    )

    @swagger_auto_schema(
        operation_summary="List all uploadable distributions",
        tags=["Retrieving Data"],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Get a single uploadable distribution",
        tags=["Retrieving Data"],
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Create a uploadable distribution",
        tags=["Adding Data"],
        request_body=DatasetDistributionSerializer,
        responses={status.HTTP_201_CREATED: DatasetDistributionSerializer()},
    )
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Update uploadable distribution by ID",
        tags=["Updating Data"],
        request_body=DatasetDistributionSerializer,
        responses={status.HTTP_200_OK: DatasetDistributionSerializer()},
    )
    def update(self, request, *args, **kwargs):
        return super().update(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Remove a uploadable distribution",
        tags=["Removing Data"],
    )
    def destroy(self, request, *args, **kwargs):
        return super().destroy(request, *args, **kwargs)


class DistributionTabularDataViewSet(ModelViewSet):
    permission_classes = (APIKeyPermission,)

    @swagger_auto_schema(
        operation_summary="Get tabular data for a single uploadable distribution",
        tags=["Retrieving Data"],
    )
    def retrieve(self, request, *args, **kwargs):
        distribution_id = kwargs.get("distributionId")
        dataset_distribution_instance = DatasetDistribution.objects.get(id=distribution_id)
        tabular_data = _resource_models_to_tabular(dataset_distribution_instance)
        tabular_data_list = list(tabular_data)
        return Response(tabular_data_list)


class DistributionCreateAfterUploadToStorage(ModelViewSet):
    permission_classes = (APIKeyPermission,)

    @swagger_auto_schema(
        operation_summary="Create UAPI type distribution",
        tags=["Adding data"],
    )
    def create(self, request, *args, **kwargs):
        distribution_id = kwargs.get("distributionId")
        dataset_id = request.data.get("dataset_id")

        metadata = Metadata.objects.get(object_id=distribution_id)
        format_obj = create_or_get_uapi_format()
        dataset = Dataset.objects.get(id=dataset_id)

        if not metadata.source and metadata.name.startswith("datasets/gov") or "datasets/gov" in metadata.name:
            url = f"https://get.data.gov.lt/{metadata.name}/:ns"
        elif metadata.source:
            url = metadata.source
        else:
            url = None

        DatasetDistribution.objects.create(
            dataset=dataset,
            download_url=url,
            format=format_obj,
            title=metadata.name,
            type="URL",
            upload_to_storage=True,
        )

        return Response(
            {"message": "UAPI DatasetDistribution created successfully"},
            status=status.HTTP_201_CREATED,
        )


class TaskViewSet(ModelViewSet):
    serializer_class = TaskSerializer
    permission_classes = (APIKeyPermission,)
    queryset = Task.objects.all()
    lookup_url_kwarg = "objectId"

    @swagger_auto_schema(
        operation_summary="List all tasks",
        tags=["Retrieving Data"],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Get a single task",
        tags=["Retrieving Data"],
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Create a task",
        tags=["Adding Data"],
        request_body=TaskSerializer,
        responses={status.HTTP_201_CREATED: TaskSerializer()},
    )
    def create(self, request, *args, **kwargs):
        title = request.data.get("title", "")
        error_text = request.data.get("error_text", "")
        task_type = request.data.get("task_type", "")
        app_name = request.data.get("app_name", "")
        model_name = request.data.get("model_name", "")
        org_id = request.data.get("org_id", "")
        model = apps.get_model(app_name, model_name)
        object_id = self.kwargs["objectId"]
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        task, created = Task.objects.update_or_create(
            object_id=object_id,
            title=title,
            defaults={
                "description": error_text,
                "content_type": ContentType.objects.get_for_model(model),
                "status": Task.CREATED,
                "type": task_type,
                "organization_id": org_id,
            },
        )

        task.save()
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)

    @swagger_auto_schema(
        operation_summary="Update task by ID",
        tags=["Updating Data"],
        request_body=TaskSerializer,
        responses={status.HTTP_200_OK: TaskSerializer()},
    )
    def partial_update(self, request, *args, **kwargs):
        return super().partial_update(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Remove a task",
        tags=["Removing Data"],
    )
    def destroy(self, request, *args, **kwargs):
        return super().destroy(request, *args, **kwargs)


class DatasetStructureViewSet(DatasetAccessMixin, CreateModelMixin, DestroyModelMixin, ListModelMixin, GenericViewSet):
    serializer_class = DatasetStructureSerializer
    permission_classes = (APIKeyPermission,)
    parser_classes = [MultiPartParser]
    lookup_url_kwarg = "structureId"

    def get_queryset(self) -> QuerySet[DatasetStructure]:
        dataset = self.get_dataset()
        queryset = DatasetStructure.objects.filter(dataset=dataset)
        return queryset

    def get_dataset(self) -> Dataset:
        dataset = get_object_or_404(Dataset, pk=self.kwargs.get("datasetId"), deleted__isnull=True)
        self._check_dataset_access(dataset)
        return dataset

    @swagger_auto_schema(
        operation_summary="Get all dataset structure entries",
        manual_parameters=[HEADER_PARAM, DATASET_ID],
        tags=[RETRIEVING_DATA_TAG],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Add a new dataset structure",
        manual_parameters=[HEADER_PARAM, DATASET_ID],
        tags=[ADDING_DATA_TAG],
        request_body=PostDatasetStructureSerializer,
        responses={status.HTTP_200_OK: DatasetStructureSerializer()},
    )
    def create(self, request, *args, **kwargs):
        if self._is_restricted_information_system(self.get_dataset()):
            raise PermissionDenied()
        serializer = PostDatasetStructureSerializer(data=request.data, context={"dataset": self.get_dataset()})
        serializer.is_valid(raise_exception=True)
        instance = serializer.save()
        serializer = DatasetStructureSerializer(instance)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_200_OK, headers=headers)

    @swagger_auto_schema(
        operation_summary="Delete dataset structure description",
        manual_parameters=[HEADER_PARAM, DATASET_ID, STRUCTURE_ID],
        tags=[REMOVING_DATA_TAG],
    )
    def destroy(self, request, *args, **kwargs):
        if self._is_restricted_information_system(self.get_dataset()):
            raise PermissionDenied()
        return super().destroy(request, *args, **kwargs)


class InternalDatasetStructureViewSet(DatasetStructureViewSet):
    organization = None

    def get_dataset(self) -> Dataset:
        dataset = get_object_or_404(
            Dataset, organization=self.organization, internal_id=self.kwargs.get("internalId"), deleted__isnull=True
        )
        self._check_dataset_access(dataset)
        return dataset

    @swagger_auto_schema(
        operation_summary="Get all dataset structure entries",
        operation_id="datasets_structure_list_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID],
        tags=[RETRIEVING_DATA_TAG],
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Add a new dataset structure",
        operation_id="datasets_structure_create_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID],
        tags=[ADDING_DATA_TAG],
        request_body=PostDatasetStructureSerializer,
        responses={status.HTTP_200_OK: DatasetStructureSerializer()},
    )
    def create(self, request, *args, **kwargs):
        return super().create(request, *args, **kwargs)

    @swagger_auto_schema(
        operation_summary="Delete dataset structure description",
        operation_id="datasets_structure_delete_internal",
        manual_parameters=[HEADER_PARAM, INTERNAL_ID, STRUCTURE_ID],
        tags=[REMOVING_DATA_TAG],
    )
    def destroy(self, request, *args, **kwargs):
        return super().destroy(request, *args, **kwargs)


class DatasetModelDownloadViewSet(CreateModelMixin, UpdateModelMixin, GenericViewSet):
    permission_classes = (HasStatsPostPermission,)

    @swagger_auto_schema(
        operation_summary="Add model statistics",
        request_body=ModelDownloadStatsSerializer,
        responses={status.HTTP_200_OK: ModelDownloadStatsSerializer()},
    )
    def create(self, request, *args, **kwargs):
        serializer = ModelDownloadStatsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        instance = ModelDownloadStats(**serializer.validated_data)
        if instance.model_requests != 0:
            try:
                ModelDownloadStats.objects.create(
                    source=instance.source,
                    model=instance.model,
                    model_format=instance.model_format,
                    model_requests=instance.model_requests,
                    model_objects=instance.model_objects,
                    created=instance.created,
                )
            except IntegrityError:
                ModelDownloadStats.objects.update_or_create(
                    source=instance.source,
                    model=instance.model,
                    model_format=instance.model_format,
                    created=instance.created,
                    defaults={
                        "model_requests": instance.model_requests,
                        "model_objects": instance.model_objects,
                    },
                )
        serializer = ModelDownloadStatsSerializer(instance)
        headers = self.get_success_headers(serializer.data)
        return Response(serializer.data, status=status.HTTP_200_OK, headers=headers)


def edp_dcat_ap_rdf(request: HttpRequest) -> HttpResponse:
    return edp_feed_response(request, "public")


def edp_dcat_ap_restricted_rdf(request: HttpRequest) -> HttpResponse:
    return edp_feed_response(request, "restricted")


STATS_SCOPES = ("public", "all")


@require_safe
def stats(request: HttpRequest) -> JsonResponse:
    """Aggregate counters for the landing page.

    ``scope=public`` counts what an anonymous visitor can reach in this instance.
    ``scope=all`` counts everything registered in it, regardless of access rights;
    an instance holding restricted data would otherwise report zero. It reveals how
    many non-public datasets exist, so it is available to staff users only.

    The counts never depend on who is asking.
    """
    scope = request.GET.get("scope", "public")
    if scope not in STATS_SCOPES:
        response = JsonResponse(
            {"error": "Unsupported scope '%s'. Use one of: %s." % (scope, ", ".join(STATS_SCOPES))},
            status=400,
        )
        response["Access-Control-Allow-Origin"] = "*"
        return response

    if scope == "all" and not request.user.is_staff:
        response = JsonResponse({"error": "scope=all is available to staff users only."}, status=403)
        response["Access-Control-Allow-Origin"] = "*"
        return response

    not_deleted = {"deleted__isnull": True, "deleted_on__isnull": True}

    if scope == "public":
        organizations = Organization.public.count()
        # AnonymousUser on purpose, not request.user: the counter must match what
        # the dataset list shows to a visitor who is not logged in.
        datasets = Dataset.restricted.for_user(AnonymousUser()).filter(search_doc__isnull=False).count()
        projects = get_projects(AnonymousUser(), approved_only=True).filter(**not_deleted).count()
    else:
        organizations = Organization.objects.filter(**not_deleted).count()
        datasets = Dataset.objects.filter(organization_id__isnull=False, **not_deleted).count()
        # Only approved use cases are counted in either scope: an unapproved one
        # has not been reviewed yet and should not appear in a public counter.
        projects = Project.objects.filter(status=Project.APPROVED, **not_deleted).count()

    response = JsonResponse(
        {
            "scope": scope,
            "organizations": organizations,
            "datasets": datasets,
            "projects": projects,
        }
    )
    # The landing page is served from another host, and the payload is aggregate
    # counts only, so it is exposed to any origin.
    response["Access-Control-Allow-Origin"] = "*"
    # scope=all is for staff only, and NoCacheMiddleware marks logged-in responses no-store.
    if scope == "public":
        response["Cache-Control"] = "public, max-age=300"
    return response
