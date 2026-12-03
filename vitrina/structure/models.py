import builtins

from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator
from django.db import models
from django.db.models import OuterRef, Q, QuerySet, F, Subquery
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from parler.models import TranslatableModel, TranslatedFields

from vitrina.classifiers.models import Status
from vitrina.models import UUIDBaseModel
from vitrina.structure import VersionStatus, VersionType, AccessType, UMLDiagramStatus, ChangeKind
from vitrina.structure.helpers import get_type_repr
from vitrina.structure.semver import VersionNumber
from vitrina.users.models import User
from enum import Enum


class StatusCode(str, Enum):
    DEVELOP = "develop"
    COMPLETED = "completed"
    DISCONT = "discont"
    DEPRECATED = "deprecated"
    WITHDRAWN = "withdrawn"


class Prefix(models.Model):
    name = models.CharField(_("Pavadinimas"), max_length=255)
    uri = models.CharField(_("URI"), max_length=255)
    content_type = models.ForeignKey(
        ContentType,
        models.SET_NULL,
        verbose_name=_("Objekto tipas"),
        null=True,
        blank=True,
    )
    object_id = models.PositiveIntegerField(_("Objekto id"), null=True, blank=True)
    object = GenericForeignKey("content_type", "object_id")

    objects = models.Manager()
    metadata_version = models.ForeignKey("Version", models.SET_NULL, verbose_name=_("Versija"), null=True, blank=True)
    # The uuid of the prefix's `PrefixElement` row in `metadata_version` (decided D-075, as `EnumItem.element_uuid`, D-072).
    element_uuid = models.CharField(_("Elemento id"), max_length=255, blank=True, default="", db_index=True)

    class Meta:
        db_table = "prefix"
        verbose_name = _("Prefiksas")
        verbose_name_plural = _("Prefiksai")

    def __str__(self):
        return self.name


class Metadata(models.Model):
    UNDEFINED = None
    PRIVATE = 0
    PROTECTED = 1
    PUBLIC = 2
    OPEN = 3
    PACKAGE = 2
    VISIBILITY_PUBLIC = 3

    uuid = models.CharField(_("Id"), max_length=255)
    name = models.CharField(_("Vardas"), max_length=400, blank=True)
    type = models.CharField(_("Tipas"), max_length=255, blank=True)
    ref = models.CharField(_("Ryšys"), max_length=255, blank=True, null=True)
    source = models.CharField(_("Šaltinis"), max_length=255, blank=True, null=True)
    prepare = models.CharField(_("Formulė"), max_length=255, blank=True, null=True)
    prepare_ast = models.JSONField(_("Formulės AST"), blank=True, null=True)
    level = models.IntegerField(_("Brandos lygis"), null=True, blank=True)
    level_given = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    average_level = models.IntegerField(_("Apskaičiuotas brandos lygis"), null=True, blank=True)
    access = models.IntegerField(
        _("Prieiga"),
        choices=AccessType.choices,
        blank=True,
        null=True,
    )
    visibility = models.PositiveIntegerField(
        _("Metaduomenų matomumas"), null=True, blank=True, validators=[MaxValueValidator(3)]
    )
    eli = models.URLField(_("Europos teisės akto identifikatorius (ELI)"), blank=True, null=True, max_length=500)
    status = models.ForeignKey(Status, models.SET_NULL, verbose_name=_("Būsena"), null=True, blank=True)
    count = models.PositiveIntegerField(_("Eilučių kiekis"), null=True, blank=True)
    prefix = models.ForeignKey(Prefix, models.SET_NULL, verbose_name=_("Prefiksas"), null=True, blank=True)
    uri = models.CharField(_("Žodyno atitikmuo"), max_length=255, blank=True)
    version = models.IntegerField(_("Versija"), blank=True)
    title = models.TextField(_("Pavadinimas"), blank=True, null=True)
    description = models.TextField(_("Aprašymas"), blank=True, null=True)
    order = models.IntegerField(_("Rikiavimo tvarka"), null=True, blank=True)
    content_type = models.ForeignKey(ContentType, models.CASCADE, verbose_name=_("Objekto tipas"))
    object_id = models.PositiveIntegerField(_("Objekto id"))
    object = GenericForeignKey("content_type", "object_id")
    dataset = models.ForeignKey("vitrina_datasets.Dataset", models.CASCADE, verbose_name=_("Duomenų rinkinys"))
    required = models.BooleanField(_("Privalomas"), null=True, blank=True)
    unique = models.BooleanField(_("Unikalus"), null=True, blank=True)
    type_args = models.CharField(_("Tipo argumentai"), max_length=255, null=True, blank=True)
    metadata_version = models.ForeignKey("Version", verbose_name=_("Versija"), on_delete=models.CASCADE, null=True)
    draft = models.BooleanField(
        _("Priskirta versijai"),
        default=True,
    )

    class Meta:
        db_table = "metadata"
        verbose_name = _("Metaduomenys")
        indexes = [
            models.Index(fields=["content_type", "object_id"], name="metadata_ct_obj_idx"),
            models.Index(
                fields=["content_type", "dataset", "metadata_version", "uuid"], name="metadata_ct_ds_mv_uuid_idx"
            ),
            models.Index(fields=["content_type", "object_id", "metadata_version"], name="metadata_ct_obj_mv_idx"),
            models.Index(fields=["content_type", "metadata_version", "name"], name="metadata_ct_mv_name_idx"),
        ]

    def __str__(self):
        return self.name

    @property
    def type_repr(self):
        if self.type:
            return get_type_repr(self)
        return ""


class ElementKeyed:
    """The reads of a legacy `Model` or `Property` through its element key `(metadata_version, element_uuid)` (D-065)."""

    def _has_key(self) -> bool:
        return bool(self.element_uuid) and self.metadata_version_id is not None

    def _key_row(self) -> "VersionElement | None":
        from vitrina.structure.element_reads import element_of

        return element_of(self.metadata_version, self.element_uuid) if self._has_key() else None

    def _key_element(self, element_type: type[models.Model]) -> models.Model | None:
        from vitrina.structure.element_reads import element_child

        return element_child(self.metadata_version, element_type, self.element_uuid) if self._has_key() else None

    def _translated(self, element_type: type[models.Model], field_name: str) -> str:
        from vitrina.structure.element_rows import translated

        element = self._key_element(element_type)
        return translated(element, field_name) if element else ""


class Base(ElementKeyed, models.Model):
    model = models.ForeignKey(
        "Model",
        models.CASCADE,
        verbose_name=_("Paveldimas modelis"),
        related_name="ref_model_base",
        null=True,
        blank=True,
    )
    # The uuid of the item's `BaseElement` row in `metadata_version` (decided D-074, as `EnumItem`, D-072).
    element_uuid = models.CharField(_("Elemento id"), max_length=255, blank=True, default="", db_index=True)

    property_list = GenericRelation("PropertyList")
    objects = models.Manager()
    metadata_version = models.ForeignKey(
        "Version", models.SET_NULL, verbose_name=_("Versija"), null=True, blank=True, related_name="bases"
    )

    class Meta:
        db_table = "base"
        verbose_name = _("Bazė")

    def __str__(self):
        element = self._key_element(BaseElement)
        return element.name if element else ""


class Model(ElementKeyed, models.Model):
    created = models.DateTimeField(blank=True, null=True, auto_now_add=True)
    dataset = models.ForeignKey("vitrina_datasets.Dataset", models.CASCADE, verbose_name=_("Duomenų rinkinys"))
    distribution = models.ForeignKey(
        "vitrina_resources.DatasetDistribution",
        models.SET_NULL,
        null=True,
        blank=True,
        verbose_name=_("Pateiktis"),
    )
    base = models.ForeignKey(
        "Base",
        models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("Bazė"),
        related_name="base_models",
    )
    is_parameterized = models.BooleanField(default=False, verbose_name=_("Parametrizuotas"))
    # The uuid of the model's element row in `metadata_version`: the key of this row (spec 6.9, D-065). "" when none.
    element_uuid = models.CharField(_("Elemento id"), max_length=255, blank=True, default="", db_index=True)

    objects = models.Manager()
    property_list = GenericRelation("PropertyList")
    params = GenericRelation("Param")
    requests = GenericRelation("vitrina_requests.RequestObject")
    metadata_version = models.ForeignKey("Version", models.SET_NULL, verbose_name=_("Versija"), null=True, blank=True)

    class Meta:
        db_table = "model"
        indexes = [
            models.Index(fields=["dataset", "metadata_version"], name="model_dataset_mv_idx"),
        ]
        verbose_name = _("Modelis")

    @property
    def name(self) -> str:
        if row := self._key_row():
            return row.name.split("/")[-1]
        return ""

    @property
    def full_name(self) -> str:
        if row := self._key_row():
            return row.name
        return ""

    @property
    def title(self) -> str:
        return self._translated(ModelElement, "title")

    @property
    def description(self) -> str:
        return self._translated(ModelElement, "description")

    @property
    def visibility(self) -> int | None:
        from vitrina.structure.element_reads import visibility_level

        element = self._key_element(ModelElement)
        return visibility_level(element.visibility) if element else None

    def __str__(self) -> str:
        return self.full_name

    def get_absolute_url(self) -> str | None:
        if self.name:
            return reverse(
                "model-structure",
                kwargs={"pk": self.dataset.pk, "model": self.name, "version_id": self.metadata_version.pk},
            )
        return None

    def get_data_url(self) -> str | None:
        if self.name:
            return reverse(
                "model-data",
                kwargs={"pk": self.dataset.pk, "model": self.name, "version_id": self.metadata_version.pk},
            )
        return None

    def get_api_url(self) -> str | None:
        if self.name:
            return reverse(
                "getall-api", kwargs={"pk": self.dataset.pk, "version_id": self.metadata_version.pk, "model": self.name}
            )
        return None

    def get_given_props(self) -> QuerySet:
        from vitrina.structure.element_reads import property_elements

        if not self._has_key():
            return self.model_properties.none()
        index = VersionElement.objects.filter(
            version_id=OuterRef("metadata_version_id"),
            uuid=OuterRef("element_uuid"),
            element_type=ContentType.objects.get_for_model(PropertyElement),
            current_id__isnull=False,
        ).values("index")[:1]
        uuids = property_elements(self.metadata_version, self.element_uuid).values("uuid")
        return (
            self.model_properties.filter(given=True, element_uuid__in=uuids)
            .annotate(element_index=Subquery(index))
            .order_by("element_index", "pk")
        )

    def get_props_excluding_base(self) -> QuerySet:
        from vitrina.structure.element_reads import props_excluding_base

        if not self._has_key():
            return self.model_properties.none()
        own = props_excluding_base(self.metadata_version, self.element_uuid).values("uuid")
        return self.get_given_props().filter(element_uuid__in=own)

    def get_acl_parents(self) -> list:
        return [self.dataset]

    def get_base_props(self) -> dict:
        base = self.base
        base_props = {}
        while base:
            base_props[base.model] = base.model.get_given_props()
            base = base.model.base
        return base_props

    @property
    def access_display_value(self) -> str:
        from vitrina.structure.element_reads import model_access

        access = model_access(self.metadata_version, self.element_uuid) if self._has_key() else None
        if access is not None:
            for type in AccessType.choices:
                if type[0] == access:
                    return type[1]
        return ""

    def is_opened(self) -> bool:
        return self.dataset.is_opened()

    def save(self, *args, **kwargs) -> None:
        if self.distribution and self.distribution.format and self.distribution.format.extension == "UAPI":
            raise ValidationError(_("Negalima priskirti Saugyklos API pateikties. Pasirinkite kitą pateiktį."))
        existing_distribution = None

        if self.pk:
            old_instance = Model.objects.get(pk=self.pk)
            existing_distribution = old_instance.distribution

        super().save(*args, **kwargs)

        if self.distribution:
            if self.distribution.metadata_version and self.distribution.metadata_version != self.metadata_version:
                return
            self.distribution.assign_element_to_version(self.metadata_version.pk)
            self.distribution.metadata_version = self.metadata_version
            self.distribution.save(update_fields=["metadata_version"])

        if existing_distribution:
            existing_distribution.delete_resource_metadata_if_has_no_models()

    def delete(self, *args, **kwargs) -> None:
        distribution = self.distribution
        super().delete(*args, **kwargs)
        if distribution:
            distribution.delete_resource_metadata_if_has_no_models()


class Property(ElementKeyed, models.Model):
    created = models.DateTimeField(blank=True, null=True, auto_now_add=True)
    model = models.ForeignKey(
        Model,
        models.CASCADE,
        verbose_name=_("Modelis"),
        related_name="model_properties",
    )
    ref_model = models.ForeignKey(
        Model,
        models.SET_NULL,
        null=True,
        blank=True,
        verbose_name=_("Susijęs modelis"),
        related_name="ref_model_properties",
    )
    property = models.ForeignKey(
        "Property",
        models.SET_NULL,
        null=True,
        blank=True,
        verbose_name=_("Tėvinė savybė"),
        related_name="child_properties",
    )
    given = models.BooleanField(_("Duota savybė"), default=True)
    # The uuid of the property's element row in `metadata_version`: the key of this row (spec 6.9, D-065). "" when none.
    element_uuid = models.CharField(_("Elemento id"), max_length=255, blank=True, default="", db_index=True)

    objects = models.Manager()
    property_list = GenericRelation("PropertyList")
    enums = GenericRelation("Enum")
    requests = GenericRelation("vitrina_requests.RequestObject")
    metadata_version = models.ForeignKey("Version", models.SET_NULL, verbose_name=_("Versija"), null=True, blank=True)

    class Meta:
        db_table = "property"
        indexes = [
            models.Index(fields=["model", "given", "metadata_version"], name="property_model_given_mv_idx"),
        ]
        verbose_name = _("Savybė")

    def get_absolute_url(self):
        if self.model.name and self.name:
            return reverse(
                "property-structure",
                kwargs={
                    "pk": self.model.dataset.pk,
                    "model": self.model.name,
                    "prop": self.name,
                    "version_id": self.metadata_version.pk,
                },
            )
        return None

    @builtins.property
    def name(self):
        if row := self._key_row():
            return row.name
        return ""

    @builtins.property
    def title(self):
        return self._translated(PropertyElement, "title")

    @builtins.property
    def description(self):
        return self._translated(PropertyElement, "description")

    @builtins.property
    def visibility(self) -> int | None:
        from vitrina.structure.element_reads import visibility_level

        element = self._key_element(PropertyElement)
        return visibility_level(element.visibility) if element else None

    def __str__(self):
        return self.name

    def get_acl_parents(self):
        return [self.model.dataset]

    def is_opened(self):
        return self.model.dataset.is_opened()


class PropertyList(models.Model):
    property = models.ForeignKey("Property", models.CASCADE, verbose_name=_("Savybė"))
    order = models.IntegerField(_("Rikiavimo tvarka"))
    content_type = models.ForeignKey(
        ContentType,
        models.CASCADE,
        verbose_name=_("Objekto tipas"),
    )
    object_id = models.PositiveIntegerField(_("Objekto id"))
    object = GenericForeignKey("content_type", "object_id")

    objects = models.Manager()
    metadata_version = models.ForeignKey("Version", models.SET_NULL, verbose_name=_("Versija"), null=True, blank=True)

    class Meta:
        db_table = "property_list"
        verbose_name = _("Savybių sąrašas")

    def __str__(self):
        return str(self.property)


class Enum(models.Model):
    name = models.CharField(_("Pavadinimas"), max_length=255)
    content_type = models.ForeignKey(
        ContentType,
        models.CASCADE,
        verbose_name=_("Objekto tipas"),
        null=True,
        blank=True,
    )
    object_id = models.PositiveIntegerField(_("Objekto id"), null=True, blank=True)
    object = GenericForeignKey("content_type", "object_id")

    objects = models.Manager()
    metadata_version = models.ForeignKey("Version", models.SET_NULL, verbose_name=_("Versija"), null=True, blank=True)

    class Meta:
        db_table = "enum"
        verbose_name = _("Pasirinkimų sąrašas")

    def __str__(self):
        return self.name


class EnumItem(ElementKeyed, models.Model):
    enum = models.ForeignKey(Enum, models.CASCADE, verbose_name=_("Pasirinkimų sąrašas"), null=True, blank=True)
    # The uuid of the item's `EnumItemElement` row in `metadata_version` (decided D-072, as `Model.element_uuid`, D-065).
    element_uuid = models.CharField(_("Elemento id"), max_length=255, blank=True, default="", db_index=True)

    objects = models.Manager()
    metadata_version = models.ForeignKey("Version", models.SET_NULL, verbose_name=_("Versija"), null=True, blank=True)

    class Meta:
        db_table = "enum_item"
        verbose_name = _("Pasirinkimas")

    def __str__(self):
        element = self._key_element(EnumItemElement)
        return element.prepare if element else ""


class Param(models.Model):
    name = models.CharField(_("Pavadinimas"), max_length=255)
    content_type = models.ForeignKey(
        ContentType,
        models.CASCADE,
        verbose_name=_("Objekto tipas"),
        null=True,
        blank=True,
    )
    object_id = models.PositiveIntegerField(_("Objekto id"), null=True, blank=True)
    object = GenericForeignKey("content_type", "object_id")

    objects = models.Manager()
    metadata_version = models.ForeignKey("Version", models.SET_NULL, verbose_name=_("Versija"), null=True, blank=True)

    class Meta:
        db_table = "param"
        verbose_name = _("Parametras")

    def __str__(self):
        return self.name


class ParamItem(ElementKeyed, models.Model):
    param = models.ForeignKey(Param, models.CASCADE, verbose_name=_("Parametras"), null=True, blank=True)
    # The uuid of the item's `ParamItemElement` row in `metadata_version` (decided D-073, as `EnumItem.element_uuid`, D-072).
    element_uuid = models.CharField(_("Elemento id"), max_length=255, blank=True, default="", db_index=True)

    objects = models.Manager()
    metadata_version = models.ForeignKey("Version", models.SET_NULL, verbose_name=_("Versija"), null=True, blank=True)

    class Meta:
        db_table = "param_item"
        verbose_name = _("Parametro dalis")

    def __str__(self):
        element = self._key_element(ParamItemElement)
        return element.name if element else ""


class Version(models.Model):
    dataset = models.ForeignKey(
        "vitrina_datasets.Dataset",
        verbose_name=_("Duomenų rinkinys"),
        on_delete=models.CASCADE,
        related_name="dataset_version",
    )
    version = models.IntegerField(_("Versija"), null=True, blank=True)
    created = models.DateTimeField(_("Sukūrimo data"), auto_now_add=True)
    released = models.DateTimeField(_("Išleidimo data"), null=True, blank=True)
    description = models.TextField(_("Aprašymas"), null=True, blank=True)
    deployed = models.DateTimeField(_("Įkėlimo į saugyklą data"), null=True, blank=True)
    discontinued = models.DateField(_("Palaikymo pabaigos data"), null=True, blank=True)
    status = models.CharField(_("Versijos būsena"), max_length=20, choices=VersionStatus.choices, null=True)
    version_type = models.CharField(
        _("Versijos tipas"), max_length=20, choices=VersionType.choices, null=True, blank=True
    )
    external_version = models.CharField(_("Versijos numeris"), max_length=50, null=True, blank=True)
    # The upstream version of an APROF (spec 5.7, decided D-094). Its row has no (major, minor, patch).
    upstream_version = models.CharField(_("Išorinės versijos numeris"), max_length=50, null=True, blank=True)
    # A draft stores its parent's numbers, the root draft 0.0.0 (spec 5.1). An APROF row has NULL numbers (D-094).
    major = models.IntegerField(_("Pagrindinis versijos numeris"), null=True, default=0)
    minor = models.IntegerField(_("Papildomas versijos numeris"), null=True, default=0)
    patch = models.IntegerField(_("Pataisos versijos numeris"), null=True, default=0)
    draft = models.BooleanField(_("Juodraštis"), default=False)
    parent = models.ForeignKey(
        "self",
        models.RESTRICT,
        verbose_name=_("Tėvinė versija"),
        related_name="children",
        null=True,
        blank=True,
    )
    base = models.ForeignKey(
        "self",
        models.SET_NULL,
        verbose_name=_("Bazinė versija"),
        related_name="based_versions",
        null=True,
        blank=True,
    )

    class Meta:
        db_table = "version"
        verbose_name = _("Versija")
        unique_together = (("dataset", "version"),)
        constraints = [
            models.UniqueConstraint(
                fields=["dataset", "major", "minor", "patch"],
                condition=Q(draft=False),
                name="version_unique_released_number",
            ),
            models.UniqueConstraint(
                fields=["parent"],
                condition=Q(draft=True, parent__isnull=False),
                name="version_one_open_draft_per_parent",
            ),
            models.UniqueConstraint(
                fields=["dataset"],
                condition=Q(draft=True, parent__isnull=True, discontinued__isnull=True),
                name="version_one_root_draft",
            ),
            models.UniqueConstraint(fields=["dataset", "upstream_version"], name="version_unique_upstream_version"),
            models.CheckConstraint(
                condition=Q(upstream_version__isnull=True)
                | Q(major__isnull=True, minor__isnull=True, patch__isnull=True),
                name="version_upstream_or_number",
            ),
        ]

    def get_absolute_url(self):
        return reverse("version-detail", kwargs={"pk": self.dataset.pk, "version_id": self.pk})

    def is_draft(self) -> bool:
        return self.draft

    def __str__(self):
        return self.upstream_version or f"v{self.version}"

    @property
    def number(self) -> VersionNumber:
        return VersionNumber(self.major, self.minor, self.patch)

    @property
    def label(self) -> str:
        """The number, with the draft marker for a draft: `1.2.3 (Juodraštis)`. An APROF shows its upstream version."""
        if self.upstream_version:
            text = self.upstream_version
        elif self.major is None:
            # An APROF draft before its import has no number yet.
            return str(_("Juodraštis"))
        else:
            text = str(self.number)
        if self.draft:
            return f"{text} ({_('Juodraštis')})"
        return text

    @property
    def sort_key(self) -> tuple[int, int, int, int]:
        """Orders versions by number, then by id (spec 6.2)."""
        return (self.major, self.minor, self.patch, self.pk)

    @property
    def title(self) -> str:
        return self.external_version or _("Juodraštis")


class Element(models.Model):
    """Fields shared by every element table (spec 6.2). Abstract: the concrete children have the tables.

    `title` and `description` are translations, declared by each child (parler cannot put them on an abstract model).
    """

    uuid = models.CharField(_("Id"), max_length=255, db_index=True)
    name = models.CharField(_("Vardas"), max_length=400, blank=True)
    uri = models.CharField(_("Žodyno atitikmuo"), max_length=255, blank=True, default="")

    class Meta:
        abstract = True


class DatasetHeader(Element, TranslatableModel):
    """The dataset row of a version, stored per version (spec 6.2, task 26). Values are the CSV strings."""

    translations = TranslatedFields(
        title=models.TextField(_("Pavadinimas"), blank=True, default=""),
        description=models.TextField(_("Aprašymas"), blank=True, default=""),
    )
    level = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    type = models.CharField(_("Tipas"), max_length=255, blank=True, default="")
    status = models.CharField(_("Būsena"), max_length=255, blank=True, default="")
    access = models.CharField(_("Prieiga"), max_length=255, blank=True, default="")
    visibility = models.CharField(_("Matomumas"), max_length=255, blank=True, default="")
    eli = models.CharField(_("Europos teisės akto identifikatorius (ELI)"), max_length=500, blank=True, default="")

    class Meta:
        db_table = "dataset_header"
        verbose_name = _("Duomenų rinkinio antraštė")


class ModelElement(Element, TranslatableModel):
    """The model row of a version, stored per variation (spec 6.2, task 27). Values are the CSV strings, as DatasetHeader.

    Not `Model`: the legacy `Model` has the properties `name`, `title`, `description` and `visibility` that its readers
    use, and they clash with the Element fields and the translations (spec 6.9). The legacy `Model` is read until 35-1.
    """

    translations = TranslatedFields(
        title=models.TextField(_("Pavadinimas"), blank=True, default=""),
        description=models.TextField(_("Aprašymas"), blank=True, default=""),
    )
    level_given = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    type = models.CharField(_("Tipas"), max_length=255, blank=True, default="")
    ref = models.CharField(_("Ryšys"), max_length=255, blank=True, default="")
    source = models.CharField(_("Šaltinis"), max_length=255, blank=True, default="")
    prepare = models.CharField(_("Formulė"), max_length=255, blank=True, default="")
    status = models.CharField(_("Būsena"), max_length=255, blank=True, default="")
    access = models.CharField(_("Prieiga"), max_length=255, blank=True, default="")
    visibility = models.CharField(_("Matomumas"), max_length=255, blank=True, default="")
    eli = models.CharField(_("Europos teisės akto identifikatorius (ELI)"), max_length=500, blank=True, default="")
    # The model's distribution link, as `Model.distribution` has it: the uuid of the resource's row, "" for none.
    distribution_uuid = models.CharField(_("Pateikties id"), max_length=255, blank=True, default="")
    is_parameterized = models.BooleanField(_("Parametrizuotas"), default=False)

    class Meta:
        db_table = "model_element"
        verbose_name = _("Modelio elementas")


class PropertyElement(Element, TranslatableModel):
    """The property row of a version, stored per variation (spec 6.2, task 28). Values are the CSV strings, as ModelElement.

    `model_uuid` is the parent link: the uuid of the model the property is in, resolved in a version through
    `VersionElement.uuid`. Not an FK to a model variation, so editing a property forks no model (spec 6.2).
    `required` and `unique` are the flags of the `type` cell, as the legacy rows hold them (spec 6.9).
    """

    translations = TranslatedFields(
        title=models.TextField(_("Pavadinimas"), blank=True, default=""),
        description=models.TextField(_("Aprašymas"), blank=True, default=""),
    )
    model_uuid = models.CharField(_("Modelio id"), max_length=255, blank=True, default="", db_index=True)
    level_given = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    type = models.CharField(_("Tipas"), max_length=255, blank=True, default="")
    type_args = models.CharField(_("Tipo argumentai"), max_length=255, blank=True, default="")
    required = models.BooleanField(_("Privalomas"), default=False)
    unique = models.BooleanField(_("Unikalus"), default=False)
    ref = models.CharField(_("Ryšys"), max_length=255, blank=True, default="")
    # The keys of the reference, as a comma list, as `PropertyList` holds them (the names that resolve).
    ref_props = models.CharField(_("Ryšio savybės"), max_length=255, blank=True, default="")
    source = models.CharField(_("Šaltinis"), max_length=255, blank=True, default="")
    prepare = models.CharField(_("Formulė"), max_length=255, blank=True, default="")
    status = models.CharField(_("Būsena"), max_length=255, blank=True, default="")
    access = models.CharField(_("Prieiga"), max_length=255, blank=True, default="")
    visibility = models.CharField(_("Matomumas"), max_length=255, blank=True, default="")
    eli = models.CharField(_("Europos teisės akto identifikatorius (ELI)"), max_length=500, blank=True, default="")

    class Meta:
        db_table = "property_element"
        verbose_name = _("Savybės elementas")


class EnumElement(Element):
    """The enum list of a version, stored per variation (spec 6.2, task 29).

    The list has no content of its own: `name` is the name of a dataset's enum, and `""` for a property's enum (its items
    name nothing). `owner_uuid` is the uuid of the property, or of the dataset header, the list is in. Its uuid is derived
    from the owner and the name (`enum_uuid` in services). It is not a row of the document, so its index is null.
    """

    owner_uuid = models.CharField(
        _("Savybės arba duomenų rinkinio id"), max_length=255, blank=True, default="", db_index=True
    )

    class Meta:
        db_table = "enum_element"
        verbose_name = _("Pasirinkimų sąrašo elementas")


class EnumItemElement(Element, TranslatableModel):
    """The item row of a version, stored per variation (spec 6.2, task 29). Values are the CSV strings, as PropertyElement.

    `enum_uuid` is the parent link: the uuid of the list the item is in, resolved in a version through `VersionElement.uuid`.
    Not an FK to a list variation, so editing an item forks no list (spec 6.2).
    """

    translations = TranslatedFields(
        title=models.TextField(_("Pavadinimas"), blank=True, default=""),
        description=models.TextField(_("Aprašymas"), blank=True, default=""),
    )
    enum_uuid = models.CharField(_("Sąrašo id"), max_length=255, blank=True, default="", db_index=True)
    level_given = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    ref = models.CharField(_("Ryšys"), max_length=255, blank=True, default="")
    source = models.CharField(_("Šaltinis"), max_length=255, blank=True, default="")
    prepare = models.CharField(_("Formulė"), max_length=255, blank=True, default="")
    status = models.CharField(_("Būsena"), max_length=255, blank=True, default="")
    access = models.CharField(_("Prieiga"), max_length=255, blank=True, default="")
    visibility = models.CharField(_("Matomumas"), max_length=255, blank=True, default="")
    eli = models.CharField(_("Europos teisės akto identifikatorius (ELI)"), max_length=500, blank=True, default="")

    class Meta:
        db_table = "enum_item_element"
        verbose_name = _("Pasirinkimo elementas")


class ParamElement(Element):
    """The param of a version, stored per variation (spec 6.2, task 30).

    The param has no content of its own: `name` is the param's name. `owner_uuid` is the uuid of the dataset header, the
    model or the resource the param is in. Its uuid is derived from the owner and the name (`param_uuid` in services). It
    is not a row of the document, so its index is null.
    """

    owner_uuid = models.CharField(_("Savininko id"), max_length=255, blank=True, default="", db_index=True)

    class Meta:
        db_table = "param_element"
        verbose_name = _("Parametro elementas")


class ParamItemElement(Element, TranslatableModel):
    """The item row of a param in a version, stored per variation (spec 6.2, task 30). Values are the CSV strings, as
    EnumItemElement.

    `param_uuid` is the parent link: the uuid of the param the item is in, resolved in a version through
    `VersionElement.uuid`. Not an FK to a param variation, so editing an item forks no param (spec 6.2).
    """

    translations = TranslatedFields(
        title=models.TextField(_("Pavadinimas"), blank=True, default=""),
        description=models.TextField(_("Aprašymas"), blank=True, default=""),
    )
    param_uuid = models.CharField(_("Parametro id"), max_length=255, blank=True, default="", db_index=True)
    level_given = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    ref = models.CharField(_("Ryšys"), max_length=255, blank=True, default="")
    source = models.CharField(_("Šaltinis"), max_length=255, blank=True, default="")
    prepare = models.CharField(_("Formulė"), max_length=255, blank=True, default="")
    status = models.CharField(_("Būsena"), max_length=255, blank=True, default="")
    access = models.CharField(_("Prieiga"), max_length=255, blank=True, default="")
    visibility = models.CharField(_("Matomumas"), max_length=255, blank=True, default="")
    eli = models.CharField(_("Europos teisės akto identifikatorius (ELI)"), max_length=500, blank=True, default="")
    count = models.PositiveIntegerField(_("Eilučių kiekis"), null=True, blank=True)

    class Meta:
        db_table = "param_item_element"
        verbose_name = _("Parametro dalies elementas")


class BaseElement(Element, TranslatableModel):
    """The base of a model in a version, stored per variation (spec 6.2, task 31). Values are the CSV strings, as
    ModelElement.

    `model_uuid` is the parent link: the uuid of the model that has the base, resolved in a version through
    `VersionElement.uuid`. `name` is the base model's name and `ref` its key, as the reader gives them. The uuid is the
    uuid of the legacy Base row, unless another model of the version shares that row (`base_element_uuid` in services).
    `status`, `visibility`, `eli` and `count` are not stored: the reader gives none of them to a base row (spec 6.9).
    """

    translations = TranslatedFields(
        title=models.TextField(_("Pavadinimas"), blank=True, default=""),
        description=models.TextField(_("Aprašymas"), blank=True, default=""),
    )
    model_uuid = models.CharField(_("Modelio id"), max_length=255, blank=True, default="", db_index=True)
    level_given = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    ref = models.CharField(_("Ryšys"), max_length=255, blank=True, default="")
    source = models.CharField(_("Šaltinis"), max_length=255, blank=True, default="")
    prepare = models.CharField(_("Formulė"), max_length=255, blank=True, default="")
    access = models.CharField(_("Prieiga"), max_length=255, blank=True, default="")

    class Meta:
        db_table = "base_element"
        verbose_name = _("Bazės elementas")


class PrefixElement(Element, TranslatableModel):
    """The prefix (namespace) of a version, stored per variation (spec 6.2, task 32). Values are the CSV strings, as
    ModelElement.

    `name` is the prefix's name, as the legacy row holds it. `owner_uuid` is the uuid of the dataset header the prefix is
    in, or "" for a prefix of the structure (the manifest). Not an FK to an owner variation, so editing a prefix forks
    no owner (spec 6.2). `access`, `visibility`, `eli`, `prepare` and `count` are not stored: no prefix row has them (6.2).
    """

    translations = TranslatedFields(
        title=models.TextField(_("Pavadinimas"), blank=True, default=""),
        description=models.TextField(_("Aprašymas"), blank=True, default=""),
    )
    owner_uuid = models.CharField(_("Savininko id"), max_length=255, blank=True, default="", db_index=True)
    level_given = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    ref = models.CharField(_("Ryšys"), max_length=255, blank=True, default="")
    source = models.CharField(_("Šaltinis"), max_length=255, blank=True, default="")
    status = models.CharField(_("Būsena"), max_length=255, blank=True, default="")

    class Meta:
        db_table = "prefix_element"
        verbose_name = _("Prefikso elementas")


class ModelScopeElement(Element, TranslatableModel):
    """The scope of a model in a version, stored per variation (spec 6.2, task 33). Values are the CSV strings, as
    ModelElement.

    `model_uuid` is the parent link: the uuid of the model the scope is in, resolved in a version through
    `VersionElement.uuid`. Not an FK to a model variation, so editing a scope forks no model (spec 6.2). `name` is the
    scope's `ref`, as the reader gives it. `source`, `status`, `visibility` and `count` are not stored: the reader gives
    none of them to a scope row (spec 6.2, D-077).
    """

    translations = TranslatedFields(
        title=models.TextField(_("Pavadinimas"), blank=True, default=""),
        description=models.TextField(_("Aprašymas"), blank=True, default=""),
    )
    model_uuid = models.CharField(_("Modelio id"), max_length=255, blank=True, default="", db_index=True)
    level_given = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    ref = models.CharField(_("Ryšys"), max_length=255, blank=True, default="")
    prepare = models.CharField(_("Formulė"), max_length=255, blank=True, default="")
    access = models.CharField(_("Prieiga"), max_length=255, blank=True, default="")
    eli = models.CharField(_("Europos teisės akto identifikatorius (ELI)"), max_length=500, blank=True, default="")

    class Meta:
        db_table = "model_scope_element"
        verbose_name = _("Srities elementas")


class DistributionElement(Element, TranslatableModel):
    """The resource row of a version, stored per variation (spec 6.2, task 34). Values are the CSV strings, as
    ModelElement.

    The row's uuid is the uuid of the distribution's legacy row, the same in every version. The dataset is
    `Version.object`, reached through `VersionElement.version`; the legacy `DatasetDistribution.dataset` FK stays,
    nullable. `title` and `description` hold the distribution's rendered texts, not the manifest cells: the export
    writes the distribution's translation (`_resource_to_tabular`). `status`, `visibility`, `eli` and `count` are not
    stored: the reader gives none of them to a resource row (spec 6.9).
    """

    translations = TranslatedFields(
        title=models.TextField(_("Pavadinimas"), blank=True, default=""),
        description=models.TextField(_("Aprašymas"), blank=True, default=""),
    )
    level_given = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    type = models.CharField(_("Tipas"), max_length=255, blank=True, default="")
    ref = models.CharField(_("Ryšys"), max_length=255, blank=True, default="")
    source = models.CharField(_("Šaltinis"), max_length=255, blank=True, default="")
    prepare = models.CharField(_("Formulė"), max_length=255, blank=True, default="")
    access = models.CharField(_("Prieiga"), max_length=255, blank=True, default="")

    class Meta:
        db_table = "distribution_element"
        verbose_name = _("Pateikties elementas")


class StructureComment(Element, TranslatableModel):
    """The structure comment of a version, stored per variation (spec 6.2, task 35-0-1). Values are the CSV strings, as
    ModelElement.

    `parent_uuid` and `parent_element_type` are the parent link: the uuid of the element above the comment in the
    manifest and its element kind, resolved in a version through `VersionElement.uuid`. A dataset comment's parent is
    the dataset header; a manifest comment has none (`""` and null). `status` is the default status when the cell is
    empty, as the export has always written it. `visibility` is not stored: the reader gives none to a comment
    (spec 6.9). Comments of enums are not stored at all (spec 6.9).
    """

    translations = TranslatedFields(
        title=models.TextField(_("Pavadinimas"), blank=True, default=""),
        description=models.TextField(_("Aprašymas"), blank=True, default=""),
    )
    parent_uuid = models.CharField(_("Elemento id"), max_length=255, blank=True, default="", db_index=True)
    parent_element_type = models.ForeignKey(
        ContentType,
        models.PROTECT,
        null=True,
        blank=True,
        verbose_name=_("Elemento tipas"),
    )
    level_given = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    ref = models.CharField(_("Ryšys"), max_length=255, blank=True, default="")
    source = models.CharField(_("Šaltinis"), max_length=255, blank=True, default="")
    prepare = models.CharField(_("Formulė"), max_length=255, blank=True, default="")
    status = models.CharField(_("Būsena"), max_length=255, blank=True, default="")
    access = models.CharField(_("Prieiga"), max_length=255, blank=True, default="")

    class Meta:
        db_table = "structure_comment"
        verbose_name = _("Struktūros komentaro elementas")


class VersionElement(models.Model):
    """One row per element per version (spec 6.2). `current` and `previous` point to the concrete child tables."""

    version = models.ForeignKey(
        Version,
        models.CASCADE,
        verbose_name=_("Versija"),
        related_name="version_elements",
        db_index=False,  # indexed by Meta.indexes
    )
    element_type = models.ForeignKey(ContentType, models.PROTECT, verbose_name=_("Elemento tipas"))
    uuid = models.CharField(_("Id"), max_length=255)
    # Copies of the element's name and parent link, for the name constraints (spec 6.2). The writers keep them.
    name = models.CharField(_("Vardas"), max_length=400, blank=True, default="")
    parent_uuid = models.CharField(_("Elemento id"), max_length=255, blank=True, default="")
    current_id = models.PositiveBigIntegerField(_("Dabartinio elemento id"), null=True, blank=True)
    previous_id = models.PositiveBigIntegerField(_("Ankstesnio elemento id"), null=True, blank=True)
    current = GenericForeignKey("element_type", "current_id")
    previous = GenericForeignKey("element_type", "previous_id")
    change = models.JSONField(_("Pakeitimai"), null=True, blank=True)
    kind = models.CharField(_("Pakeitimo tipas"), max_length=10, choices=ChangeKind.choices, null=True, blank=True)
    origin = models.ForeignKey(
        Version,
        models.RESTRICT,
        verbose_name=_("Kilmės versija"),
        related_name="origin_elements",
    )
    index = models.IntegerField(_("Eilės numeris"), null=True, blank=True)
    implied = models.JSONField(_("Numatytos reikšmės"), null=True, blank=True)

    def __str__(self) -> str:
        return self.name

    def get_absolute_url(self) -> str | None:
        """The legacy page of a model or property row, which the dataset history links to. None for other kinds."""
        element = self.current
        if not self.name or element is None:
            return None
        if isinstance(element, ModelElement):
            return reverse(
                "model-structure",
                kwargs={
                    "pk": self.version.dataset_id,
                    "model": self.name.split("/")[-1],
                    "version_id": self.version_id,
                },
            )
        if isinstance(element, PropertyElement):
            model = VersionElement.objects.filter(
                version_id=self.version_id,
                element_type=ContentType.objects.get_for_model(ModelElement),
                uuid=element.model_uuid,
                current_id__isnull=False,
            ).first()
            if model is None or not model.name:
                return None
            return reverse(
                "property-structure",
                kwargs={
                    "pk": self.version.dataset_id,
                    "model": model.name.split("/")[-1],
                    "prop": self.name,
                    "version_id": self.version_id,
                },
            )
        return None

    class Meta:
        db_table = "version_element"
        verbose_name = _("Versijos elementas")
        # The name constraints of distributions and scopes are partial indexes, made by migration 0053: their predicate
        # needs the content type ids, which the model cannot know.
        constraints = [
            models.UniqueConstraint(fields=["version", "uuid"], name="version_element_unique_uuid"),
            models.UniqueConstraint(
                fields=["version", "element_type", "current_id"],
                condition=Q(current_id__isnull=False),
                name="version_element_unique_current",
            ),
            models.UniqueConstraint(
                fields=["version", "element_type", "previous_id"],
                condition=Q(previous_id__isnull=False),
                name="version_element_unique_previous",
            ),
        ]
        indexes = [
            models.Index(fields=["version"], name="version_element_version_idx"),
            models.Index(fields=["element_type", "current_id"], name="version_element_type_cur_idx"),
            models.Index(fields=["element_type", "previous_id"], name="version_element_type_prev_idx"),
        ]


class ServiceMember(models.Model):
    """A dataset version that is a member of a UAPI data service version (spec 5.7, 6.2)."""

    service_version = models.ForeignKey(
        Version,
        models.CASCADE,
        verbose_name=_("Paslaugos versija"),
        related_name="members",
    )
    version = models.ForeignKey(
        Version,
        models.CASCADE,
        verbose_name=_("Duomenų rinkinio versija"),
        related_name="service_memberships",
    )
    object = models.ForeignKey(
        "vitrina_datasets.Dataset",
        models.CASCADE,
        verbose_name=_("Duomenų rinkinys"),
        related_name="service_memberships",
    )

    class Meta:
        db_table = "service_member"
        verbose_name = _("Paslaugos narys")
        constraints = [
            models.UniqueConstraint(fields=["service_version", "object"], name="service_member_unique_object"),
        ]
        indexes = [
            models.Index(fields=["version"], name="service_member_version_idx"),
        ]


class MetadataVersion(models.Model):
    UNDEFINED = None
    PRIVATE = 0
    PROTECTED = 1
    PUBLIC = 2
    OPEN = 3

    version = models.ForeignKey(Version, verbose_name=_("Versija"), on_delete=models.CASCADE)
    metadata = models.ForeignKey(Metadata, verbose_name=_("Metaduomenys"), on_delete=models.CASCADE)

    # Metadata changes that are included in version
    name = models.CharField(_("Vardas"), max_length=255, blank=True, null=True)
    type = models.CharField(_("Tipas"), max_length=255, blank=True, null=True)
    required = models.BooleanField(_("Privalomas"), null=True, blank=True)
    unique = models.BooleanField(_("Unikalus"), null=True, blank=True)
    type_args = models.CharField(_("Tipo argumentai"), max_length=255, null=True, blank=True)
    ref = models.CharField(_("Ryšys"), max_length=255, blank=True, null=True)
    source = models.CharField(_("Šaltinis"), max_length=255, blank=True, null=True)
    prepare = models.CharField(_("Formulė"), max_length=255, blank=True, null=True)
    level_given = models.IntegerField(_("Duotas brandos lygis"), null=True, blank=True)
    access = models.IntegerField(_("Prieiga"), choices=AccessType.choices, blank=True, null=True)
    base = models.ForeignKey(
        "Base",
        models.SET_NULL,
        blank=True,
        null=True,
        verbose_name=_("Bazė"),
    )
    status = models.ForeignKey(Status, models.PROTECT, verbose_name=_("Būsena"), null=True, blank=True)

    class Meta:
        db_table = "metadata_version"
        verbose_name = _("Metaduomenų versija")
        unique_together = (("metadata", "version"),)

    @property
    def type_repr(self):
        if self.type:
            return get_type_repr(self)
        return ""


class ModelScope(models.Model):
    # Null for the rows the element code writes: they link to the model by `ModelScopeElement.model_uuid` (spec 6.2).
    model = models.ForeignKey(Model, models.CASCADE, related_name="model_scopes", null=True, blank=True)
    metadata_version = models.ForeignKey("Version", models.CASCADE, verbose_name=_("Versija"))
    # The uuid of the scope's `ModelScopeElement` row in `metadata_version` (decided D-076, as `Prefix.element_uuid`, D-075).
    element_uuid = models.CharField(_("Elemento id"), max_length=255, blank=True, default="", db_index=True)


class ManifestState(models.TextChoices):
    QUEUED = "queued", _("Eilėje")
    RESOLVING = "resolving", _("Sprendžiama")
    CHECKING = "checking", _("Tikrinama")
    DONE = "done", _("Baigta")
    FAILED = "failed", _("Klaida")


MANIFEST_ACTIVE_STATES = (ManifestState.QUEUED, ManifestState.RESOLVING, ManifestState.CHECKING)


class Manifest(models.Model):
    """Cached `simple` document of one version, built from its own rows (spec 6.5)."""

    version = models.OneToOneField(Version, on_delete=models.CASCADE, related_name="manifest")
    spinta_version = models.CharField(max_length=50, blank=True, null=True)
    document = models.JSONField(blank=True, null=True)
    stale = models.BooleanField(default=True)
    built_at = models.DateTimeField(blank=True, null=True)
    state = models.CharField(max_length=20, choices=ManifestState.choices, default=ManifestState.QUEUED)
    state_at = models.DateTimeField(blank=True, null=True, help_text="When the current state was set.")
    task_id = models.CharField(max_length=255, blank=True, null=True)
    error = models.TextField(blank=True, null=True)
    # Messages of the `lang` rows that the last import ignored. Kept on each run until the next import (spec 6.9).
    import_errors = models.JSONField(default=list, blank=True)


class StructureImportState(models.TextChoices):
    QUEUED = "queued", _("Eilėje")
    RUNNING = "running", _("Vykdoma")
    FAILED = "failed", _("Klaida")
    DONE = "done", _("Baigta")


class StructureImport(models.Model):
    """An uploaded structure file for a draft and the state of its import job (spec 6.6). Spinta reads the file (task 40)."""

    version = models.ForeignKey(Version, on_delete=models.CASCADE, related_name="structure_imports")
    state = models.CharField(max_length=20, choices=StructureImportState.choices, default=StructureImportState.QUEUED)
    state_at = models.DateTimeField(default=timezone.now, help_text="When the current state was set.")
    task_id = models.CharField(max_length=255, blank=True, null=True)
    file_name = models.CharField(max_length=255)
    # The language of the file's texts (spec 6.9), chosen on the form.
    language = models.CharField(max_length=10, default="lt")
    # The file as it was uploaded, unchanged.
    content = models.BinaryField()
    sha256 = models.CharField(max_length=64)
    error = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)


class ValidationStatus(models.TextChoices):
    PENDING = "PENDING", _("Pending")
    VALID = "VALID", _("Valid")
    INVALID = "INVALID", _("Invalid")


class ManifestValidationEntry(UUIDBaseModel):
    manifest_file = models.FileField(upload_to="manifest_files/", verbose_name="Manifest File")
    validation_status = models.CharField(
        max_length=10, choices=ValidationStatus.choices, default=ValidationStatus.PENDING
    )
    error_message = models.TextField(blank=True, null=True)

    def __str__(self):
        return f"Manifest [{self.pk}] - {self.validation_status}"


class UMLDiagram(UUIDBaseModel):
    class Meta:
        verbose_name = _("UML diagrama")
        verbose_name_plural = _("UML diagramos")

    mermaid = models.TextField(verbose_name=_("UML diagrama mermaid sintaksės formatu."), null=True)
    version_counter = models.PositiveIntegerField(
        default=0, editable=False, help_text="Incremented on every structure change to detect stale UML diagrams."
    )
    status = models.CharField(default=UMLDiagramStatus.OUTDATED, choices=UMLDiagramStatus.choices)
    error_message = models.TextField(null=True, blank=True, editable=False)
    metadata_version = models.OneToOneField(
        Version, null=False, blank=True, on_delete=models.CASCADE, related_name="uml_diagram"
    )

    def initiate_update(self, user: User | None = None) -> None:
        from vitrina.structure.tasks import update_uml_diagram

        user_id = user.pk if user else None
        self.status = UMLDiagramStatus.PENDING
        self.error_message = None
        update_uml_diagram.delay(self.pk, _reversion_user_id=user_id)
        self.save(update_fields=["status", "error_message", "updated_at"])

    def invalidate(self) -> None:
        self.version_counter = F("version_counter") + 1
        self.status = UMLDiagramStatus.OUTDATED
        self.save(update_fields=["version_counter", "status", "updated_at"])
