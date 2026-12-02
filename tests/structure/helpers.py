"""Test helpers for structure imports."""

from uuid import uuid4

from django.contrib.contenttypes.models import ContentType

from vitrina.structure import spinta as adapter
from vitrina.structure.factories import get_or_create_root_draft
from vitrina.structure.manifest import render_manifest
from vitrina.structure.manifest_build import base_arguments, build_manifest, dependency_documents
from vitrina.structure.services import create_structure_objects
from vitrina.structure.models import DatasetHeader, DistributionElement, Metadata, ModelElement, VersionElement
from vitrina.structure.spinta import flatten, unflatten


def import_structure(structure, metadata_version=None):
    """Import a structure and build its Manifest, as the post-processing job does, so exports can read it (spec 6.5)."""
    version = create_structure_objects(structure, metadata_version)
    if version is not None:
        build_manifest(version)
    return version


def as_lt(document: dict) -> dict:
    """The document in Lithuanian, as Spinta takes it: each language map is its Lithuanian text (spec 6.9)."""
    return flatten(document, "lt")


def lt_arguments(version) -> dict:
    """The `copy` arguments of `version`'s base, in Lithuanian (spec 6.9). Empty when there is no base."""
    return {
        key: [as_lt(document) for document in value] if key == "base" else value
        for key, value in base_arguments(version).items()
    }


def lt_dependencies(version) -> list[dict]:
    """The dependency documents of `version`, in Lithuanian (spec 6.4, 6.5)."""
    return [as_lt(document) for document in dependency_documents(version)]


def expected_manifest(version) -> dict:
    """The document a Manifest of `version` holds: the Spinta copy of each language, merged back into the maps (spec 6.9)."""
    own = render_manifest(version)
    return unflatten({language: adapter.copy(flatten(own, language), "simple") for language in adapter.languages()})


def add_element_row(version, element, uuid_: str, name: str = "", parent_uuid: str = ""):
    """The `VersionElement` row of `element` in `version`, as the writers make it (no `Metadata` row, spec 6.2)."""
    return VersionElement.objects.create(
        version=version,
        element_type=ContentType.objects.get_for_model(type(element)),
        uuid=uuid_,
        name=name,
        parent_uuid=parent_uuid,
        current_id=element.pk,
        origin=version,
    )


def add_model_element(version, name: str, uuid_: str | None = None, **values):
    """A model of `version` with the element name `name` (a `ModelElement` and its row, no `Metadata` row)."""
    uuid_ = uuid_ or str(uuid4())
    element = ModelElement.objects.create(uuid=uuid_, name=name, **values)
    add_element_row(version, element, uuid_, name)
    return element


def add_distribution_element(version, name: str, uuid_: str | None = None, **values):
    """The resource row of `version` named `name` (a `DistributionElement` and its row, no `Metadata` row)."""
    uuid_ = uuid_ or str(uuid4())
    element = DistributionElement.objects.create(uuid=uuid_, name=name, **values)
    add_element_row(version, element, uuid_, name)
    return element


def legacy_metadata_row(**fields) -> Metadata:
    """A legacy `Metadata` row, for a test whose subject is the old table: a backfill migration's input, or a row a write must leave alone."""
    return Metadata.objects.create(**{"uuid": str(uuid4()), "version": 1, **fields})


def link_distribution_element(distribution, name: str):
    """Gives `distribution` the element key of a resource row named `name` in its dataset's root draft (no `Metadata` row)."""
    version = get_or_create_root_draft(distribution.dataset)
    element_uuid = str(uuid4())
    add_distribution_element(version, name, uuid_=element_uuid)
    distribution.element_uuid = element_uuid
    distribution.metadata_version = version
    distribution.save(update_fields=["element_uuid", "metadata_version"])
    return distribution


def distribution_element_name(distribution) -> str:
    """The name of the resource row of `distribution` (its element key, see `link_distribution_element`)."""
    return DistributionElement.objects.get(uuid=distribution.element_uuid).name


def add_header_element(version, name: str):
    """The dataset header of `version` with the name `name` (a `DatasetHeader` and its row, no `Metadata` row)."""
    header = DatasetHeader.objects.create(uuid=str(uuid4()), name=name)
    add_element_row(version, header, header.uuid, name)
    return header


def restore_legacy_metadata(version) -> None:
    """Writes the `Metadata` rows of the legacy models, properties, enum items, param items, bases, prefixes and scopes of
    `version`, as the import wrote them before the stop (35-1-16, 35-1-17 units 01 to 04). Scopes: `restore_scope_metadata`.

    The backfills of the element rows read these rows (D-065). The content is the element row's, so each backfill gets the
    content the import had. The row's uuid is the element key.
    """
    from vitrina.classifiers.models import Status
    from vitrina.structure.element_reads import access_level, visibility_level
    from vitrina.structure.models import (
        Base,
        BaseElement,
        EnumItem,
        EnumItemElement,
        Metadata,
        Model,
        ModelElement,
        ParamItem,
        ParamItemElement,
        Prefix,
        PrefixElement,
        Property,
        PropertyElement,
    )

    for model, element_model in ((Model, ModelElement), (Property, PropertyElement)):
        for legacy in model.objects.filter(metadata_version=version).exclude(element_uuid=""):
            row = VersionElement.objects.filter(
                version=version,
                element_type=ContentType.objects.get_for_model(element_model),
                uuid=legacy.element_uuid,
                current_id__isnull=False,
            ).first()
            if row is None:  # an implicit parent (D-024) has no element row, and no `Metadata` row to restore
                continue
            element = row.current
            Metadata.objects.create(
                uuid=legacy.element_uuid,
                dataset=version.dataset,
                content_type=ContentType.objects.get_for_model(model),
                object_id=legacy.pk,
                metadata_version=version,
                name=element.name,
                uri=element.uri,
                type=element.type,
                ref=element.ref,
                source=element.source,
                prepare=element.prepare,
                level_given=element.level_given,
                status=Status.objects.filter(codename=element.status).first(),
                access=access_level(element.access),
                visibility=visibility_level(element.visibility),
                eli=element.eli,
                title=element.safe_translation_getter("title", any_language=True) or "",
                description=element.safe_translation_getter("description", any_language=True) or "",
                version=1,
                order=row.index,
                **(
                    {"required": element.required, "unique": element.unique, "type_args": element.type_args}
                    if element_model is PropertyElement
                    else {}
                ),
            )
    for legacy in EnumItem.objects.filter(metadata_version=version).exclude(element_uuid=""):
        row = VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(EnumItemElement),
            uuid=legacy.element_uuid,
            current_id__isnull=False,
        ).first()
        if row is None:
            continue
        element = row.current
        Metadata.objects.create(
            uuid=legacy.element_uuid,
            dataset=version.dataset,
            content_type=ContentType.objects.get_for_model(EnumItem),
            object_id=legacy.pk,
            metadata_version=version,
            name=element.name,
            uri=element.uri,
            ref=element.ref,
            source=element.source,
            prepare=element.prepare,
            level_given=element.level_given,
            status=Status.objects.filter(codename=element.status).first(),
            access=access_level(element.access),
            visibility=visibility_level(element.visibility),
            eli=element.eli,
            title=element.safe_translation_getter("title", any_language=True) or "",
            description=element.safe_translation_getter("description", any_language=True) or "",
            version=1,
            order=row.index,
        )
    for legacy in ParamItem.objects.filter(metadata_version=version).exclude(element_uuid=""):
        row = VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(ParamItemElement),
            uuid=legacy.element_uuid,
            current_id__isnull=False,
        ).first()
        if row is None:
            continue
        element = row.current
        Metadata.objects.create(
            uuid=legacy.element_uuid,
            dataset=version.dataset,
            content_type=ContentType.objects.get_for_model(ParamItem),
            object_id=legacy.pk,
            metadata_version=version,
            name=element.name,
            uri=element.uri,
            ref=element.ref,
            source=element.source,
            prepare=element.prepare,
            level_given=element.level_given,
            count=element.count,
            status=Status.objects.filter(codename=element.status).first(),
            access=access_level(element.access),
            visibility=visibility_level(element.visibility),
            eli=element.eli,
            title=element.safe_translation_getter("title", any_language=True) or "",
            description=element.safe_translation_getter("description", any_language=True) or "",
            version=1,
            order=row.index,
        )
    for legacy in Base.objects.filter(metadata_version=version).exclude(element_uuid=""):
        row = VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(BaseElement),
            uuid=legacy.element_uuid,
            current_id__isnull=False,
        ).first()
        if row is None:
            continue
        element = row.current
        Metadata.objects.create(
            uuid=legacy.element_uuid,
            dataset=version.dataset,
            content_type=ContentType.objects.get_for_model(Base),
            object_id=legacy.pk,
            metadata_version=version,
            name=element.name,
            uri=element.uri,
            ref=element.ref,
            source=element.source,
            prepare=element.prepare,
            level_given=element.level_given,
            access=access_level(element.access),
            title=element.safe_translation_getter("title", any_language=True) or "",
            description=element.safe_translation_getter("description", any_language=True) or "",
            version=1,
            order=row.index,
        )
    for legacy in Prefix.objects.filter(metadata_version=version).exclude(element_uuid=""):
        row = VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(PrefixElement),
            uuid=legacy.element_uuid,
            current_id__isnull=False,
        ).first()
        if row is None:
            continue
        element = row.current
        Metadata.objects.create(
            uuid=legacy.element_uuid,
            dataset=version.dataset,
            content_type=ContentType.objects.get_for_model(Prefix),
            object_id=legacy.pk,
            metadata_version=version,
            name=element.name,
            uri=element.uri,
            ref=element.ref,
            source=element.source,
            status=Status.objects.filter(codename=element.status).first(),
            level_given=element.level_given,
            title=element.safe_translation_getter("title", any_language=True) or "",
            description=element.safe_translation_getter("description", any_language=True) or "",
            version=1,
            order=row.index,
        )


def restore_scope_metadata(version) -> None:
    """Writes the `Metadata` rows of the scopes of `version`, as the import wrote them before unit 05 (35-1-17).

    Only the scope tests call it: the rows the scope backfills read (0047, 0067, 0069). The row's uuid is the element key.
    """
    from vitrina.structure.element_reads import access_level
    from vitrina.structure.models import Metadata, ModelScope, ModelScopeElement

    for legacy in ModelScope.objects.filter(metadata_version=version).exclude(element_uuid=""):
        row = VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(ModelScopeElement),
            uuid=legacy.element_uuid,
            current_id__isnull=False,
        ).first()
        if row is None:
            continue
        element = row.current
        Metadata.objects.create(
            uuid=legacy.element_uuid,
            dataset=version.dataset,
            content_type=ContentType.objects.get_for_model(ModelScope),
            object_id=legacy.pk,
            metadata_version=version,
            name=element.name,
            uri=element.uri,
            ref=element.ref,
            prepare=element.prepare,
            level_given=element.level_given,
            access=access_level(element.access),
            eli=element.eli,
            title=element.safe_translation_getter("title", any_language=True) or "",
            description=element.safe_translation_getter("description", any_language=True) or "",
            version=1,
            order=row.index,
        )


def restore_distribution_and_comment_metadata(version) -> None:
    """Writes the `Metadata` rows of the distributions and the structure comments of `version`, as the import wrote them
    before the stop (35-1-18). The backfills read these rows (0049, 0051, 0055). The row's uuid is the element key.
    """
    from vitrina.classifiers.models import Status
    from vitrina.comments.models import Comment
    from vitrina.resources.models import DatasetDistribution
    from vitrina.structure.element_reads import access_level
    from vitrina.structure.models import DistributionElement, Metadata, StructureComment

    distribution_ct = ContentType.objects.get_for_model(DatasetDistribution)
    for distribution in DatasetDistribution.objects.filter(metadata_version=version).exclude(element_uuid=""):
        row = VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(DistributionElement),
            uuid=distribution.element_uuid,
            current_id__isnull=False,
        ).first()
        if row is None or Metadata.objects.filter(content_type=distribution_ct, object_id=distribution.pk).exists():
            continue
        element = row.current
        Metadata.objects.create(
            uuid=distribution.element_uuid,
            dataset=version.dataset,
            content_type=distribution_ct,
            object_id=distribution.pk,
            metadata_version=version,
            name=element.name,
            uri=element.uri,
            type=element.type,
            ref=element.ref,
            source=element.source,
            prepare=element.prepare,
            level_given=element.level_given,
            access=access_level(element.access),
            title=element.safe_translation_getter("title", any_language=True) or "",
            description=element.safe_translation_getter("description", any_language=True) or "",
            version=1,
            order=row.index,
        )
    comment_ct = ContentType.objects.get_for_model(Comment)
    for row in VersionElement.objects.filter(
        version=version, element_type=ContentType.objects.get_for_model(StructureComment), current_id__isnull=False
    ):
        comment = Comment.objects.filter(
            element_type=ContentType.objects.get_for_model(VersionElement), element_id=row.pk
        ).first()
        if comment is None:
            continue
        element = row.current
        Metadata.objects.create(
            uuid=row.uuid,
            dataset=version.dataset,
            content_type=comment_ct,
            object_id=comment.pk,
            metadata_version=version,
            name="",
            uri=element.uri,
            ref=element.ref,
            source=element.source,
            prepare=element.prepare,
            level_given=element.level_given,
            status=Status.objects.filter(codename=element.status).first(),
            access=access_level(element.access),
            title=element.safe_translation_getter("title", any_language=True) or "",
            description=element.safe_translation_getter("description", any_language=True) or "",
            version=1,
            order=row.index,
        )


def metadata_of(obj):
    """The `Metadata` rows of `obj`, by content type and object id (the rows the removed `GenericRelation` gave, D-080)."""
    from vitrina.structure.models import Metadata

    return Metadata.objects.filter(content_type=ContentType.objects.get_for_model(obj), object_id=obj.pk)
