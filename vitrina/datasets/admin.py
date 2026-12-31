import csv
import math
from datetime import datetime, timedelta

from django.contrib import admin
from django.db.models import (
    DateTimeField,
    DurationField,
    ExpressionWrapper,
    F,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
)
from django.db.models.functions import Coalesce, Substr
from django.http import StreamingHttpResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from django.utils.safestring import mark_safe, SafeString
from django.utils.text import smart_split, unescape_string_literal
from django.utils.translation import gettext_lazy as _
from parler.admin import TranslatableAdmin

from vitrina.datasets.admin_forms import QualityAnnotationAdminForm, QualityMeasurementAdminForm
from vitrina.datasets.forms import DatasetAdminForm
from vitrina.datasets.models import (
    Dataset,
    DatasetGroup,
    MeasurementTitleItem,
    Attribution,
    Type,
    Relation,
    DatasetReport,
    Contact,
    GeoportalDataServiceTypeValue,
    DCATResourceSubclass,
    DatasetRelation,
    QualityAnnotation,
    QualityAnnotationBody,
    QualityMeasurement,
    Measurement,
    MeasurementTitle,
)
from vitrina.filters import FormatFilter
from vitrina.helpers import get_current_domain, join_br
from vitrina.orgs.models import Organization, Representative
from vitrina.resources.models import DatasetDistribution
from vitrina.structure.services import to_row
from vitrina.admin import RevisionCommentVersionAdmin


TagModel = Dataset.tags.tag_model


class AttributionAdmin(RevisionCommentVersionAdmin):
    list_display = (
        "name",
        "title",
    )


class DatasetAdmin(TranslatableAdmin, RevisionCommentVersionAdmin):
    search_fields = ("translations__title",)
    list_display = ("title", "description", "is_public")
    form = DatasetAdminForm
    # Issue #2771: new multi-value field is shown read-only in admin.
    readonly_fields = ("uuid", "endpoint_description")

    def has_change_permission(self, request, obj=None):
        """Control who can edit datasets"""
        return request.user.has_perm("vitrina_datasets.change_dataset")

    def has_delete_permission(self, request, obj=None):
        """Control who can delete datasets"""
        return request.user.has_perm("vitrina_datasets.delete_dataset")

    def has_add_permission(self, request):
        """Control who can add datasets"""
        return request.user.has_perm("vitrina_datasets.add_dataset")

    def get_readonly_fields(self, request, obj=None):
        """Make fields readonly for view-only users"""
        readonly_fields = list(super().get_readonly_fields(request, obj))

        if request.user.has_perm("vitrina_datasets.view_dataset") and not request.user.has_perm(
            "vitrina_datasets.change_dataset"
        ):
            excluded_fields = set(DatasetAdminForm.Meta.exclude)
            readonly_fields.extend(field.name for field in self.model._meta.fields if field.name not in excluded_fields)

        return readonly_fields


class GroupAdmin(TranslatableAdmin, RevisionCommentVersionAdmin):
    list_display = ("title",)


class TypeAdmin(TranslatableAdmin, RevisionCommentVersionAdmin):
    list_display = ("title",)


class DCATResourceSubclassAdmin(TranslatableAdmin, RevisionCommentVersionAdmin):
    list_display = ("title", "description")


class RelationAdmin(TranslatableAdmin, RevisionCommentVersionAdmin):
    list_display = ("title",)


class DatasetLateFilter(admin.SimpleListFilter):
    title = _("Vėluoja")

    parameter_name = "late"

    def lookups(self, request, model_admin):
        return [
            ("yes", _("Taip")),
            ("no", _("Ne")),
        ]

    def queryset(self, request, queryset):
        if self.value() not in ("yes", "no"):
            return queryset

        last_updated = (
            DatasetDistribution.objects.filter(dataset=OuterRef("pk"))
            .annotate(effective_updated=Coalesce("data_last_updated", "created"))
            .filter(effective_updated__isnull=False)
            .order_by("-effective_updated")
            .values("effective_updated")[:1]
        )
        update_period = ExpressionWrapper(F("frequency__hours") * timedelta(hours=1), output_field=DurationField())
        late_datasets = Dataset.objects.annotate(last_updated=Subquery(last_updated)).filter(
            frequency__hours__gt=0,
            last_updated__lt=ExpressionWrapper(timezone.now() - update_period, output_field=DateTimeField()),
        )
        if self.value() == "yes":
            return queryset.filter(pk__in=late_datasets.values("pk"))
        return queryset.exclude(pk__in=late_datasets.values("pk"))


class DatasetReportAdmin(RevisionCommentVersionAdmin):
    list_display = (
        "root_organization_display",
        "organization_display",
        "title_display",
        "coordinators_display",
        "managers_display",
        "vda_display",
        "distribution_published_display",
        "frequency_display",
        "spinta_modified_display",
        "distribution_modified_display",
        "late_display",
    )
    list_display_links = None
    search_fields = (
        "translations__title",
        "organization__title",
        "creator_text",
        "representatives__email",
        "organization__representatives__email",
    )
    list_filter = (
        FormatFilter,
        DatasetLateFilter,
        "organization",
    )
    change_list_template = "vitrina/datasets/admin/dataset_report_change_list.html"

    def has_module_permission(self, request):
        return request.user.has_perm("vitrina_datasets.view_datasetreport")

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def get_queryset(self, request):
        titled_datasets = Dataset.objects.filter(translations__title__isnull=False)
        root_organization = Organization.objects.filter(
            path=Substr(OuterRef("organization__path"), 1, Organization.steplen)
        ).order_by()
        return (
            super()
            .get_queryset(request)
            .filter(
                pk__in=titled_datasets.values("pk"),
                deleted__isnull=True,
                deleted_on__isnull=True,
                organization_id__isnull=False,
                status=Dataset.HAS_DATA,
            )
            .annotate(
                root_organization_id=Subquery(root_organization.values("pk")),
                root_organization_title=Subquery(root_organization.values("title")),
            )
            .select_related("organization", "frequency")
            .prefetch_related(
                "translations",
                "tags",
                "representatives",
                "organization__representatives",
                "datasetdistribution_set__format",
            )
        )

    def get_search_results(self, request, queryset, search_term):
        for word in smart_split(search_term):
            if word[0] in "\"'" and word[0] == word[-1]:
                word = unescape_string_literal(word)
            vda_datasets = Dataset.objects.filter(
                tags__name__iexact="vda",
                organization__in=Organization.objects.filter(
                    Q(representatives__email__icontains="@stat.gov.lt") & Q(representatives__email__icontains=word)
                ).values("pk"),
            )
            queryset = queryset.filter(
                Q(pk__in=Dataset.objects.filter(translations__title__icontains=word).values("pk"))
                | Q(organization__title__icontains=word)
                | Q(creator_text__icontains=word)
                | Q(pk__in=Dataset.objects.filter(representatives__email__icontains=word).values("pk"))
                | Q(pk__in=vda_datasets.values("pk"))
            )
        return queryset, False

    def organization_display(self, obj):
        if obj.organization:
            if len(obj.organization.title) >= 40:
                title = obj.organization.title[:40] + "..."
            else:
                title = obj.organization.title
            return format_html(
                '<a href="{}" target="_blank">{}</a>',
                obj.organization.get_absolute_url(),
                title,
            )
        elif obj.creator_text:
            if len(obj.creator_text) >= 40:
                return obj.creator_text[:40] + "..."
            else:
                return obj.creator_text
        return "-"

    organization_display.short_description = _("Institucija")
    organization_display.allow_tags = True

    def root_organization_display(self, obj):
        if obj.root_organization_id:
            if len(obj.root_organization_title) >= 40:
                title = obj.root_organization_title[:40] + "..."
            else:
                title = obj.root_organization_title
            return format_html(
                '<a href="{}" target="_blank">{}</a>',
                reverse("organization-detail", kwargs={"pk": obj.root_organization_id}),
                title,
            )
        return "-"

    root_organization_display.short_description = _("Tėvinė institucija")
    root_organization_display.allow_tags = True

    def title_display(self, obj):
        if len(obj.title) >= 40:
            title = obj.title[:40] + "..."
        else:
            title = obj.title
        return format_html('<a href="{}" target="_blank">{}</a>', obj.get_absolute_url(), title)

    title_display.short_description = _("Duomenų rinkinys")
    title_display.allow_tags = True

    def _coordinators(self, obj: Dataset) -> list[str]:
        return [
            representative.email
            for representative in obj.representatives.all()
            if representative.role in Representative.COORDINATOR_ROLES
        ]

    def _managers(self, obj: Dataset) -> list[str]:
        return [
            representative.email
            for representative in obj.representatives.all()
            if representative.role in Representative.MANAGER_ROLES
        ]

    def _vda_representatives(self, obj: Dataset) -> list[str]:
        if not obj.organization or not any(tag.name.lower() == "vda" for tag in obj.tags.all()):
            return []
        return [
            representative.email
            for representative in obj.organization.representatives.all()
            if "@stat.gov.lt" in representative.email.lower()
        ]

    def _emails_display(self, emails: list[str]) -> SafeString | str:
        return join_br("{}", ([email] for email in emails)) or "-"

    def coordinators_display(self, obj: Dataset) -> SafeString | str:
        return self._emails_display(self._coordinators(obj))

    coordinators_display.short_description = _("Koordinatoriai")
    coordinators_display.allow_tags = True

    def managers_display(self, obj: Dataset) -> SafeString | str:
        return self._emails_display(self._managers(obj))

    managers_display.short_description = _("Tvarkytojai")
    managers_display.allow_tags = True

    def vda_display(self, obj):
        return self._emails_display(self._vda_representatives(obj))

    vda_display.short_description = _("VDA tvarkytojai")
    vda_display.allow_tags = True

    def _format_date(self, date: datetime | None) -> str:
        return timezone.localtime(date).strftime("%Y-%m-%d %H:%M") if date else "-"

    def distribution_published_display(self, obj):
        created_dates = [distribution.created for distribution in obj.datasetdistribution_set.all()]
        return self._format_date(min(filter(None, created_dates), default=None))

    distribution_published_display.short_description = mark_safe(_("Pateikties pirmo</br>publikavimo data saugykloje"))

    def frequency_display(self, obj):
        if obj.frequency:
            return obj.frequency.title
        return "-"

    frequency_display.short_description = mark_safe(_("Duomenų atnaujinimo</br>periodiškumas"))

    def spinta_modified_display(self, obj):
        distributions = [distribution for distribution in obj.datasetdistribution_set.all() if distribution.modified]
        latest = max(distributions, key=lambda distribution: distribution.modified, default=None)
        if latest and latest.is_spinta:
            return self._format_date(latest.data_last_updated)
        return "-"

    spinta_modified_display.short_description = mark_safe(_("Duomenys atnaujinti</br>saugykloje"))

    def _last_updated(self, obj: Dataset) -> datetime | None:
        dates = [
            distribution.data_last_updated or distribution.created for distribution in obj.datasetdistribution_set.all()
        ]
        return max(filter(None, dates), default=None)

    def distribution_modified_display(self, obj):
        return self._format_date(self._last_updated(obj))

    distribution_modified_display.short_description = mark_safe(_("Metaduomenys atnaujinti</br>kataloge"))

    def _late_for(self, obj: Dataset) -> timedelta | None:
        last_updated = self._last_updated(obj)
        if not last_updated or not obj.frequency or not obj.frequency.hours:
            return None
        late_for = timezone.now() - last_updated - timedelta(hours=obj.frequency.hours)
        return late_for if late_for > timedelta() else None

    def _is_late_for(self, obj):
        late_for = self._late_for(obj)
        if not late_for:
            return ""
        if late_for.days > 0:
            if late_for.days == 1:
                return _(f"Vėluoja {late_for.days} dieną")
            return _(f"Vėluoja {late_for.days} dienas")
        hours = math.ceil(late_for.seconds / 3600)
        if hours == 1:
            return _(f"Vėluoja {hours} valandą")
        return _(f"Vėluoja {hours} valandas")

    def _is_late_for_days(self, obj):
        late_for = self._late_for(obj)
        return late_for.days if late_for else 0

    def late_display(self, obj):
        late_for = self._is_late_for(obj)
        if late_for:
            return format_html('<span style="color: red;">{}</span>', late_for)
        return "-"

    late_display.short_description = _("Vėluoja")
    late_display.allow_tags = True

    def changelist_view(self, request, extra_context=None):
        result = super().changelist_view(request, extra_context)
        if request.GET.get("format") and request.GET.get("format") == "csv":
            if change_list := result.context_data.get("cl"):
                stream = self._export_dataset_report(change_list.queryset, request)
                result = StreamingHttpResponse(stream, content_type="text/csv")
                result["Content-Disposition"] = "attachment; filename=Ataskaita.csv"
                result["Cache-Control"] = "no-cache"
                result["X-Accel-Buffering"] = "no"
        return result

    def _export_dataset_report(self, queryset, request):
        class _Stream(object):
            def write(self, value):
                return value

        cols = {
            "root_organization": _("Tėvinė institucija"),
            "organization": _("Institucija"),
            "dataset_title": _("Duomenų rinkinio pavadinimas"),
            "coordinators": _("Koodinatoriai"),
            "managers": _("Tvarkytojai"),
            "vda_representatives": _("VDA tvarkytojai"),
            "dataset_url": _("Duomenų rinkinio nuoroda"),
            "created": _("Pateikties pirmo publikavimo data saugykloje"),
            "frequency": _("Duomenų atnaujinimo periodiškumas"),
            "spinta_modified": _("Duomenys atnaujinti saugykloje"),
            "modified": _("Metaduomenys atnaujinti kataloge"),
            "late": _("Vėlavimas, dienomis"),
        }
        rows = self._get_dataset_report(cols, queryset, request)
        rows = ({v: row[k] for k, v in cols.items()} for row in rows)

        stream = _Stream()
        yield stream.write(b"\xef\xbb\xbf")

        writer = csv.DictWriter(stream, fieldnames=cols.values(), delimiter=";")
        yield writer.writeheader()
        for row in rows:
            yield writer.writerow(row)

    def _get_dataset_report(self, cols, queryset, request):
        domain = get_current_domain(request)
        for item in queryset:
            yield to_row(
                cols.keys(),
                {
                    "organization": item.organization.title,
                    "root_organization": item.root_organization_title or "-",
                    "dataset_title": item.title,
                    "coordinators": "\n".join(self._coordinators(item)) or "-",
                    "managers": "\n".join(self._managers(item)) or "-",
                    "vda_representatives": "\n".join(self._vda_representatives(item)) or "-",
                    "dataset_url": "%s%s" % (domain, item.get_absolute_url()),
                    "created": self.distribution_published_display(item),
                    "frequency": self.frequency_display(item),
                    "spinta_modified": self.spinta_modified_display(item),
                    "modified": self.distribution_modified_display(item),
                    "late": self._is_late_for_days(item),
                },
            )


class ContactAdmin(RevisionCommentVersionAdmin):
    list_display = (
        "email",
        "phone_display",
        "content_type_display",
        "content_object_display",
    )
    search_fields = ("email", "phone", "content_object")
    title = _("Kontaktai")

    def phone_display(self, obj):
        return obj.phone

    phone_display.short_description = _("Telefono numeris")

    def content_type_display(self, obj):
        return obj.content_type

    content_type_display.short_description = _("Kontaktinio objekto tipas")

    def content_object_display(self, obj):
        return obj.content_object

    content_object_display.short_description = _("Kontaktinis objektas")


class GeoportalDataServiceTypeValueInline(admin.TabularInline):
    model = GeoportalDataServiceTypeValue
    extra = 0


class DatasetRelationAdmin(RevisionCommentVersionAdmin):
    list_display = ("dataset", "relation", "part_of")
    search_fields = ("dataset", "relation", "part_of")
    list_filter = ("relation",)

    def get_queryset(self, request) -> QuerySet[DatasetRelation]:
        return super().get_queryset(request).select_related("dataset", "relation", "part_of")


@admin.register(TagModel)
class DatasetTagAdmin(RevisionCommentVersionAdmin):
    list_display = ("name", "count")
    search_fields = ("name",)

    def has_add_permission(self, request):
        return request.user.has_perm("vitrina_datasets.add_tagulous_dataset_tags")

    def has_change_permission(self, request, obj=None):
        return request.user.has_perm("vitrina_datasets.change_tagulous_dataset_tags")

    def has_delete_permission(self, request, obj=None):
        return request.user.has_perm("vitrina_datasets.delete_tagulous_dataset_tags")

    def get_actions(self, request):
        actions = super().get_actions(request)

        # Remove merge action for view-only users
        if not request.user.has_perm("vitrina_datasets.change_tagulous_dataset_tags"):
            actions.pop("merge_tags", None)

        return actions

    def get_readonly_fields(self, request, obj=None):
        if not request.user.has_perm("vitrina_datasets.change_tagulous_dataset_tags"):
            return [field.name for field in self.model._meta.fields]
        return []


@admin.register(QualityAnnotationBody)
class QualityAnnotationBodyAdmin(RevisionCommentVersionAdmin):
    list_display = ["uuid", "value"]


@admin.register(QualityAnnotation)
class QualityAnnotationAdmin(RevisionCommentVersionAdmin):
    form = QualityAnnotationAdminForm
    list_display = ["uuid", "codename"]
    filter_horizontal = ["has_target_dataset", "has_target_distribution", "has_body"]


@admin.register(MeasurementTitle)
class MeasurementTitleAdmin(RevisionCommentVersionAdmin):
    list_display = ["uuid", "value"]


class MeasurementTitleItemInline(admin.TabularInline):
    model = MeasurementTitleItem
    extra = 1
    min_num = 1
    validate_min = True


@admin.register(Measurement)
class MeasurementAdmin(RevisionCommentVersionAdmin):
    list_display = ["uuid", "codename"]
    inlines = [MeasurementTitleItemInline]


@admin.register(QualityMeasurement)
class QualityMeasurementAdmin(RevisionCommentVersionAdmin):
    form = QualityMeasurementAdminForm
    list_display = ["uuid", "codename", "value"]
    filter_horizontal = ["is_measurement_of", "computed_on_dataset", "computed_on_distribution"]


admin.site.register(Dataset, DatasetAdmin)
admin.site.register(DatasetRelation, DatasetRelationAdmin)
admin.site.register(Attribution, AttributionAdmin)
admin.site.register(DatasetGroup, GroupAdmin)
admin.site.register(Type, TypeAdmin)
admin.site.register(DCATResourceSubclass, DCATResourceSubclassAdmin)
admin.site.register(Relation, RelationAdmin)
admin.site.register(DatasetReport, DatasetReportAdmin)
admin.site.register(Contact, ContactAdmin)
