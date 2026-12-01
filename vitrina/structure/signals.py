from typing import Any

from django.contrib.contenttypes.models import ContentType
from django.db.models import Model as DjangoModel, Q
from django.db.models.signals import post_save, post_delete

from vitrina.resources.models import DatasetDistribution
from vitrina.structure.manifest_build import schedule_manifest_job
from vitrina.structure import VersionStatus
from vitrina.structure.models import (
    Base,
    BaseElement,
    DatasetHeader,
    DistributionElement,
    Enum,
    EnumElement,
    EnumItem,
    EnumItemElement,
    Manifest,
    Metadata,
    Model,
    ModelElement,
    ModelScopeElement,
    Param,
    ParamElement,
    ParamItem,
    ParamItemElement,
    Prefix,
    PrefixElement,
    Property,
    PropertyElement,
    PropertyList,
    StructureComment,
    UMLDiagram,
    VersionElement,
)

METADATA_STRUCTURE_FIELDS = {
    "name",
    "type",
    "ref",
    "visibility",
    "required",
}

# The concrete element tables (spec 6.2). A save or delete of one of their rows changes the versions that hold it.
ELEMENT_MODELS = (
    DatasetHeader,
    ModelElement,
    PropertyElement,
    EnumElement,
    EnumItemElement,
    ParamElement,
    ParamItemElement,
    BaseElement,
    PrefixElement,
    ModelScopeElement,
    DistributionElement,
    StructureComment,
)

STRUCTURE_MODELS = (
    Metadata,
    Model,
    Property,
    Base,
    Enum,
    EnumItem,
    Param,
    ParamItem,
    Prefix,
    PropertyList,
    DatasetDistribution,
    *ELEMENT_MODELS,
    VersionElement,
)


def _versions_of(instance: DjangoModel) -> set[int]:
    """The versions of a row: its own version, or for an element row the versions that hold it (spec 6.5)."""
    if isinstance(instance, VersionElement):
        return {instance.version_id}
    if isinstance(instance, ELEMENT_MODELS):
        holders = VersionElement.objects.filter(element_type=ContentType.objects.get_for_model(instance))
        holders = holders.filter(Q(current_id=instance.pk) | Q(previous_id=instance.pk))
        return set(holders.values_list("version_id", flat=True))
    metadata_version_id = getattr(instance, "metadata_version_id", None)
    return {metadata_version_id} if metadata_version_id else set()


def _bump_uml_version(instance: DjangoModel) -> None:
    for version_id in _versions_of(instance):
        try:
            UMLDiagram.objects.get(metadata_version_id=version_id).invalidate()
        except UMLDiagram.DoesNotExist:
            pass


def _on_save(
    sender: type[DjangoModel],
    instance: DjangoModel,
    update_fields: frozenset[str] | None = None,
    **kwargs: Any,
) -> None:
    if sender is Metadata and update_fields is not None and not METADATA_STRUCTURE_FIELDS.intersection(update_fields):
        return
    _bump_uml_version(instance)


def _on_delete(
    sender: type[DjangoModel],
    instance: DjangoModel,
    **kwargs: Any,
) -> None:
    _bump_uml_version(instance)


def _on_change(sender: type[DjangoModel], instance: DjangoModel, **kwargs: Any) -> None:
    """A change of a draft makes its Manifest stale and starts the post-processing job after commit (spec 6.5)."""
    for version_id in _versions_of(instance):
        Manifest.objects.filter(version_id=version_id, version__status=VersionStatus.DRAFT).update(stale=True)
        schedule_manifest_job(version_id)


for _model in STRUCTURE_MODELS:
    post_save.connect(_on_save, sender=_model, weak=False)
    post_delete.connect(_on_delete, sender=_model, weak=False)
    post_save.connect(_on_change, sender=_model, weak=False)
    post_delete.connect(_on_change, sender=_model, weak=False)
