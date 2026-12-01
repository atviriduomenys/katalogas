import factory
import uuid

from factory.django import DjangoModelFactory

from vitrina.structure import VersionStatus
from vitrina.structure import access as structure_access
from vitrina.structure.services import open_root_draft
from vitrina.structure.models import (
    Model,
    ModelScope,
    Metadata,
    Property,
    Prefix,
    Enum,
    EnumItem,
    Param,
    ParamItem,
    Base,
    Version,
    UMLDiagram,
)


class VersionFactory(DjangoModelFactory):
    class Meta:
        model = Version

    dataset = factory.SubFactory("vitrina.datasets.factories.DatasetFactory")
    status = VersionStatus.DRAFT
    draft = factory.LazyAttribute(lambda o: o.status == VersionStatus.DRAFT)
    version = factory.Sequence(lambda n: n + 1)

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        # A dataset has one open root draft, and DatasetFactory already made it: return that one.
        if kwargs.get("draft") and kwargs.get("parent") is None and (root := open_root_draft(kwargs["dataset"])):
            return root
        return super()._create(model_class, *args, **kwargs)


def get_or_create_root_draft(dataset) -> Version:
    """The open root draft of `dataset`, created if there is none."""
    return open_root_draft(dataset) or VersionFactory(dataset=dataset, status=VersionStatus.DRAFT)


class MetadataFactory(DjangoModelFactory):
    class Meta:
        model = Metadata

    uuid = factory.LazyFunction(lambda: uuid.uuid4())  # looked up at call time, so tests can seed it
    dataset = factory.SubFactory("vitrina.datasets.factories.DatasetFactory")
    name = factory.Faker("word")
    title = factory.Faker("catch_phrase")
    description = factory.Faker("catch_phrase")
    version = 1
    access = structure_access.OPEN
    visibility = structure_access.UNDEFINED

    metadata_version = factory.LazyAttribute(lambda o: get_or_create_root_draft(o.dataset))
    type = ""
    ref = ""
    source = ""
    prepare = ""
    prepare_ast = ""
    uri = ""


class ModelFactory(DjangoModelFactory):
    class Meta:
        model = Model

    metadata_version = factory.SubFactory(VersionFactory)
    dataset = factory.SelfAttribute("metadata_version.dataset")


class BaseFactory(DjangoModelFactory):
    class Meta:
        model = Base

    model = factory.SubFactory(ModelFactory)
    metadata_version = factory.SelfAttribute("model.metadata_version")


class PropertyFactory(DjangoModelFactory):
    class Meta:
        model = Property

    model = factory.SubFactory(ModelFactory)
    metadata_version = factory.SelfAttribute("model.metadata_version")


class EnumFactory(DjangoModelFactory):
    class Meta:
        model = Enum

    name = factory.Faker("word")
    metadata_version = factory.SubFactory(VersionFactory)


class EnumItemFactory(DjangoModelFactory):
    class Meta:
        model = EnumItem

    enum = factory.SubFactory(EnumFactory)
    metadata_version = factory.SelfAttribute("enum.metadata_version")


class PrefixFactory(DjangoModelFactory):
    class Meta:
        model = Prefix

    name = factory.Faker("word")
    metadata_version = factory.SubFactory(VersionFactory)


class ParamFactory(DjangoModelFactory):
    class Meta:
        model = Param

    name = factory.Faker("word")
    metadata_version = factory.SubFactory(VersionFactory)


class ParamItemFactory(DjangoModelFactory):
    class Meta:
        model = ParamItem

    param = factory.SubFactory(ParamFactory)
    metadata_version = factory.SelfAttribute("param.metadata_version")


class UMLDiagramFactory(DjangoModelFactory):
    class Meta:
        model = UMLDiagram

    metadata_version = factory.SubFactory(VersionFactory)


class ModelScopeFactory(DjangoModelFactory):
    class Meta:
        model = ModelScope

    model = factory.SubFactory(ModelFactory)
    metadata_version = factory.SelfAttribute("model.metadata_version")
