"""The walk of the cross-dataset references: the models of other datasets that a dataset's models refer to (spec 6.1, 6.4).

It replaces the SQL view `dsa_model_dependencies`. It reads the element rows (`VersionElement`, `ModelElement`,
`PropertyElement`, `BaseElement`) and the `DEPENDENCY` pins, and no legacy row.

A reference resolves in the version that holds the referencing element (D-063):
- a model of that version first;
- else in the version the pin names for the target dataset (`DatasetRelation.target_version`; a NULL target does not resolve);
- else, with no pin row, in the default version of the target dataset: its latest release, else its open draft (spec 6.4).
"""

from __future__ import annotations

from collections.abc import Iterator

from django.contrib.contenttypes.models import ContentType

from vitrina.datasets.models import Dataset, DatasetRelation, Relation
from vitrina.structure.models import BaseElement, ModelElement, PropertyElement, Version, VersionElement
from vitrina.structure.services import default_target

MAX_DEPTH = 20
REF_TYPES = ("ref", "backref", "generic")


class _Index:
    """The current element rows of one version, by their parent links (spec 6.2)."""

    def __init__(self, models: dict[str, ModelElement], properties: dict[str, list], bases: dict[str, BaseElement]):
        self.models = models
        self.properties = properties
        self.bases = bases
        self.uuid_by_name: dict[str, str] = {}
        for uuid, model in models.items():
            self.uuid_by_name.setdefault(model.name, uuid)


class _Walk:
    def __init__(self) -> None:
        self._indexes: dict[int, _Index] = {}
        self._pins: dict[int, dict[int, Version | None]] = {}
        self._defaults: dict[int, Version | None] = {}
        self._resolved: dict[tuple[int, str], tuple[Version, str] | None] = {}

    def index(self, version: Version) -> _Index:
        if version.pk not in self._indexes:
            self._indexes[version.pk] = self._load(version)
        return self._indexes[version.pk]

    def _load(self, version: Version) -> _Index:
        types = {
            model: ContentType.objects.get_for_model(model).pk for model in (ModelElement, PropertyElement, BaseElement)
        }
        rows = VersionElement.objects.filter(
            version=version, element_type_id__in=types.values(), current_id__isnull=False
        ).values_list("element_type_id", "uuid", "current_id")
        model_of = {pk: model for model, pk in types.items()}
        uuids: dict[type, dict[int, str]] = {model: {} for model in types}
        for type_id, uuid, current_id in rows:
            uuids[model_of[type_id]][current_id] = uuid

        models = {
            uuids[ModelElement][pk]: element
            for pk, element in ModelElement.objects.in_bulk(list(uuids[ModelElement])).items()
        }
        properties: dict[str, list[PropertyElement]] = {}
        for pk, element in PropertyElement.objects.in_bulk(list(uuids[PropertyElement])).items():
            properties.setdefault(element.model_uuid, []).append(element)
        bases = {
            element.model_uuid: element for element in BaseElement.objects.in_bulk(list(uuids[BaseElement])).values()
        }
        return _Index(models, properties, bases)

    def pins(self, version: Version) -> dict[int, Version | None]:
        """The `DEPENDENCY` pins of `version`, by the dataset they name. A None value is a pin with no target."""
        if version.pk not in self._pins:
            rows = (
                DatasetRelation.objects.filter(version=version, relation__name=Relation.DEPENDENCY)
                .select_related("target_version")
                .order_by("pk")
            )
            pins: dict[int, Version | None] = {}
            for row in rows:
                pins.setdefault(row.part_of_id, row.target_version)
            self._pins[version.pk] = pins
        return self._pins[version.pk]

    def default(self, dataset_id: int) -> Version | None:
        """The default version of a dataset, as `default_target`: its latest release, else its open draft (spec 6.4)."""
        if dataset_id not in self._defaults:
            dataset = Dataset.objects.select_related("subclass").get(pk=dataset_id)
            self._defaults[dataset_id] = default_target(dataset)
        return self._defaults[dataset_id]

    def resolve(self, name: str, version: Version) -> tuple[Version, str] | None:
        """The model `name` as seen from `version`: its version and element uuid. None when it does not resolve."""
        key = (version.pk, name)
        if key not in self._resolved:
            self._resolved[key] = self._find(name, version)
        return self._resolved[key]

    def _find(self, name: str, version: Version) -> tuple[Version, str] | None:
        index = self.index(version)
        if name in index.uuid_by_name:
            return version, index.uuid_by_name[name]
        rows = VersionElement.objects.filter(
            element_type=ContentType.objects.get_for_model(ModelElement),
            current_id__isnull=False,
            name=name,
        ).values_list("version_id", "uuid", "version__dataset_id")
        by_dataset: dict[int, dict[int, str]] = {}
        for version_id, uuid, dataset_id in rows:
            by_dataset.setdefault(dataset_id, {}).setdefault(version_id, uuid)
        pins = self.pins(version)
        for dataset_id in sorted(by_dataset):
            target = pins[dataset_id] if dataset_id in pins else self.default(dataset_id)
            if target is not None and target.pk in by_dataset[dataset_id]:
                return target, by_dataset[dataset_id][target.pk]
        return None

    def hops(self, version: Version, uuid: str, root_dataset_id: int) -> Iterator[tuple[Version, str]]:
        """The models that the model `uuid` of `version` refers to.

        The cross-dataset rule of the view (`0018`): a model of the root dataset follows all its references, a model of
        another dataset only the properties that its `ref` names. A base is always followed.
        """
        index = self.index(version)
        model = index.models.get(uuid)
        if model is None:
            return
        follow_all = version.dataset_id == root_dataset_id
        keys = {key for key in "".join(model.ref.split()).split(",") if key}
        for prop in index.properties.get(uuid, []):
            if prop.type not in REF_TYPES or not prop.ref:
                continue
            if not follow_all and prop.name not in keys:
                continue
            if target := self.resolve(prop.ref.lstrip("/"), version):
                yield target
        base = index.bases.get(uuid)
        if base is not None and base.name:
            if target := self.resolve(base.name, version):
                yield target

    def expand(
        self, root: Version, root_uuid: str, version: Version, uuid: str, path: tuple[str, ...], rows: set
    ) -> None:
        """Adds a row for each path that reaches another dataset, and walks on from each model (depth limit, path guard)."""
        if len(path) > MAX_DEPTH:
            return
        for child_version, child_uuid in self.hops(version, uuid, root.dataset_id):
            if child_uuid in path:
                continue
            child_path = (*path, child_uuid)
            if child_version.dataset_id != root.dataset_id:
                name = self.index(child_version).models[child_uuid].name
                rows.add(
                    (
                        root.pk,
                        root_uuid,
                        root.dataset_id,
                        child_version.pk,
                        child_version.dataset_id,
                        child_uuid,
                        name,
                        child_path,
                    )
                )
            self.expand(root, root_uuid, child_version, child_uuid, child_path, rows)


def _root_uuids(version: Version) -> list[str]:
    """The uuids of the current models of `version`."""
    return list(
        VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(ModelElement),
            current_id__isnull=False,
        ).values_list("uuid", flat=True)
    )


def dependent_models(dataset: Dataset, version: Version | None = None) -> list[dict]:
    """The models of other datasets that the models of `dataset` refer to, in `version` or in every version of it.

    A row has the root model (`root_element_uuid`, `root_version_id`, `root_dataset_id`), the child model
    (`child_element_uuid`, `child_version_id`, `child_dataset_id`, `child_full_name`), the `path` of element uuids and the
    `depth`. `root_model_id` and `child_model_id` are None: they are legacy `Model` pks, which the walk does not read (task 36).
    """
    roots = [version] if version is not None else list(Version.objects.filter(dataset=dataset).order_by("pk"))
    walk = _Walk()
    rows: set[tuple] = set()
    for root in roots:
        for uuid in _root_uuids(root):
            walk.expand(root, uuid, root, uuid, (uuid,), rows)
    ordered = sorted(rows, key=lambda row: (row[0], row[1], -(len(row[7]) - 1), row[5], row[3], row[7]))
    return [
        {
            "root_model_id": None,
            "root_version_id": root_version_id,
            "root_dataset_id": root_dataset_id,
            "root_element_uuid": root_uuid,
            "child_model_id": None,
            "child_version_id": child_version_id,
            "child_dataset_id": child_dataset_id,
            "child_element_uuid": child_uuid,
            "child_full_name": child_name,
            "path": "->".join(path),
            "depth": len(path) - 1,
        }
        for root_version_id, root_uuid, root_dataset_id, child_version_id, child_dataset_id, child_uuid, child_name, path in ordered
    ]
