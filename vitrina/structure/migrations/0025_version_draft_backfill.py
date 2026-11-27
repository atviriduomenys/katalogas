from django.db import migrations
from django.db.models import Count
from django.db.models.deletion import CASCADE, SET_NULL

# Spec 6.9: a resource with several old drafts keeps its most recently created draft (the highest number) and drops the
# others. Before a draft is dropped, the kept draft's refs are re-pointed to its own models by name, its PropertyList is
# rebuilt from its own properties, and the automated comments and tasks on its elements are copied to the kept draft's
# matching elements where the kept draft has no such comment. The originals stay. Other rows outside the dropped draft
# may not point into it, except a property's ref to a model: its model name stays in the ref and the link is nulled.

# Automated validation output on a draft's elements.
ATTACHED = {"vitrina_comments.Comment", "vitrina_tasks.Task"}
# Links that are nulled when the target is dropped, keeping the name in the ref.
NULLED = {("vitrina_structure.Property", "ref_model")}
# Fields that name the owner of an element: Property.model, Base.model, EnumItem.enum, ParamItem.param, and so on.
OWNERS = ("model", "enum", "param")


def _names(apps, ct_id, version_id):
    """The names of the elements of one content type in a version, by object id."""
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    return dict(
        Metadata.objects.filter(content_type_id=ct_id, metadata_version_id=version_id).values_list("object_id", "name")
    )


def _repoint_and_rebuild(apps, kept, source, ids):
    """Re-points the kept draft's refs to its own models, and rebuilds its PropertyList rows from its own properties.

    `source` is the dropped draft whose PropertyList keys are used, as the kept draft does not store them.
    """
    Property = apps.get_model("vitrina_structure", "Property")
    PropertyList = apps.get_model("vitrina_structure", "PropertyList")
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    mo, pr = ids["model"], ids["property"]

    kept_model = _names(apps, mo, kept)
    model_by_name = {name: pk for pk, name in kept_model.items()}
    refs = list(
        Property.objects.filter(metadata_version_id=kept, ref_model__isnull=False).values_list("id", "ref_model_id")
    )
    target_name = dict(
        Metadata.objects.filter(content_type_id=mo, object_id__in={r for _, r in refs}).values_list("object_id", "name")
    )
    for prop_id, ref_model_id in refs:
        if ref_model_id in kept_model:
            continue
        if same := model_by_name.get(target_name.get(ref_model_id)):
            Property.objects.filter(pk=prop_id).update(ref_model_id=same)

    kept_prop = _names(apps, pr, kept)
    kept_owner = dict(Property.objects.filter(metadata_version_id=kept).values_list("id", "model_id"))
    prop_by_key = {(kept_owner.get(pk), name): pk for pk, name in kept_prop.items()}
    ref_now = dict(Property.objects.filter(metadata_version_id=kept).values_list("id", "ref_model_id"))
    ref_text = dict(
        Metadata.objects.filter(content_type_id=mo, metadata_version_id=kept).values_list("object_id", "ref")
    )

    # Keys of a property are not stored in the kept draft, so they come from the source draft's rows, by name.
    source_prop = _names(apps, pr, source)
    source_model = _names(apps, mo, source)
    source_owner = dict(Property.objects.filter(metadata_version_id=source).values_list("id", "model_id"))
    keys = {}
    for row in PropertyList.objects.filter(metadata_version_id=source, content_type_id=pr).order_by("order", "id"):
        owner = (source_model.get(source_owner.get(row.object_id)), source_prop.get(row.object_id))
        keys.setdefault(owner, []).append(source_prop.get(row.property_id))

    PropertyList.objects.filter(metadata_version_id=kept).delete()
    for model_id in kept_model:
        names = [x.strip() for x in (ref_text.get(model_id) or "").split(",") if x.strip()]
        for order, key in enumerate(names, 1):
            if key_id := prop_by_key.get((model_id, key)):
                PropertyList.objects.create(
                    content_type_id=mo, object_id=model_id, order=order, property_id=key_id, metadata_version_id=kept
                )
    for prop_id, name in kept_prop.items():
        owner = (kept_model.get(kept_owner.get(prop_id)), name)
        if not (ref_model := ref_now.get(prop_id)):
            continue
        for order, key in enumerate(keys.get(owner, []), 1):
            if key_id := prop_by_key.get((ref_model, key)):
                PropertyList.objects.create(
                    content_type_id=pr, object_id=prop_id, order=order, property_id=key_id, metadata_version_id=kept
                )


def _versioned(model):
    return any(f.name == "metadata_version" for f in model._meta.concrete_fields)


def _element_models(apps, metadata=True):
    """The models whose rows belong to one version, the version itself excluded."""
    Version = apps.get_model("vitrina_structure", "Version")
    return [
        model
        for model in apps.get_models()
        if model is not Version
        and _versioned(model)
        and (metadata or model._meta.label != "vitrina_structure.Metadata")
    ]


def _attached_to(apps, version_id):
    """The elements of a version by model label, as (model, ids). Includes the version itself."""
    Version = apps.get_model("vitrina_structure", "Version")
    targets = {}
    for model in _element_models(apps):
        if ids := list(model._base_manager.filter(metadata_version_id=version_id).values_list("pk", flat=True)):
            targets[model._meta.label] = (model, ids)
    targets["vitrina_structure.Version"] = (Version, [version_id])
    return targets


def _content_type_id(apps, element):
    ContentType = apps.get_model("contenttypes", "ContentType")
    return ContentType.objects.get(app_label=element._meta.app_label, model=element._meta.model_name).pk


def _outside_links(apps, version_id):
    """Rows outside a version that still point into one of its elements or into the version itself."""
    Version = apps.get_model("vitrina_structure", "Version")
    targets = _attached_to(apps, version_id)
    content_type = {
        label: _content_type_id(apps, element)
        for label, (element, _) in targets.items()
        if label != "vitrina_structure.Version"
    }
    found = []
    for model in apps.get_models():
        for field in model._meta.concrete_fields:
            if not (field.is_relation and field.many_to_one or field.one_to_one):
                continue
            if field.related_model._meta.label not in targets:
                continue
            if field.remote_field.on_delete is CASCADE and not _versioned(model):
                continue  # a child of an element, deleted with it
            if (model._meta.label, field.name) in NULLED:
                continue
            ids = targets[field.related_model._meta.label][1]
            qs = model._base_manager.filter(**{f"{field.attname}__in": ids})
            if model is Version:
                qs = qs.exclude(pk=version_id)
            elif _versioned(model):
                qs = qs.exclude(metadata_version_id=version_id)
            if count := qs.count():
                found.append(f"{model._meta.label}.{field.name} ({count})")
        if model._meta.label in ATTACHED:
            continue
        if {"content_type", "object_id"} <= {f.name for f in model._meta.concrete_fields}:
            for label, ct_id in content_type.items():
                ids = targets[label][1]
                qs = model._base_manager.filter(content_type_id=ct_id, object_id__in=ids)
                if _versioned(model):
                    qs = qs.exclude(metadata_version_id=version_id)
                if count := qs.count():
                    found.append(f"{model._meta.label} via object_id to {label} ({count})")
    return found


def _element_keys(apps, version_id):
    """Each element of a version, as (model label, pk), with a key that the same element has in another draft.

    The key is the element's name, with the key of its owner before it. It is None for an element with no name.
    """
    Metadata = apps.get_model("vitrina_structure", "Metadata")
    names = {
        (ct_id, object_id): name
        for ct_id, object_id, name in Metadata.objects.filter(metadata_version_id=version_id).values_list(
            "content_type_id", "object_id", "name"
        )
    }
    ct_of, parent = {}, {}
    for model in _element_models(apps, metadata=False):
        label = model._meta.label
        ct_of[label] = _content_type_id(apps, model)
        owner = next((f for f in model._meta.concrete_fields if f.name in OWNERS and f.many_to_one), None)
        for pk, owner_id in model._base_manager.filter(metadata_version_id=version_id).values_list(
            "pk", owner.attname if owner else "pk"
        ):
            parent[(label, pk)] = (
                (owner.related_model._meta.label, owner_id) if owner and owner_id is not None else None
            )

    keys = {}

    def key(node):
        if node not in keys:
            owner = parent[node]
            owner_key = key(owner) if owner in parent else None
            keys[node] = (node[0], owner_key, names.get((ct_of[node[0]], node[1])))
        return keys[node]

    return {node: key(node) for node in parent}


def _counterparts(apps, dropped, kept):
    """Each element of a dropped draft, as (label, pk), with the element of the kept draft that has the same key.

    An element with no counterpart, or with an ambiguous key, maps to the kept version.
    """
    Version = apps.get_model("vitrina_structure", "Version")
    version_label = Version._meta.label
    index = {}
    kept_keys = _element_keys(apps, kept)
    for node in sorted(kept_keys):
        index[kept_keys[node]] = None if kept_keys[node] in index else node
    mapping = {(version_label, dropped): (version_label, kept)}
    for node, key in _element_keys(apps, dropped).items():
        mapping[node] = index.get(key) or (version_label, kept)
    return mapping


def _copy_row(model, row, **changes):
    """A copy of a row, with its own creation and modification times, and the given fields changed."""
    values = {f.attname: getattr(row, f.attname) for f in model._meta.concrete_fields if not f.primary_key}
    values.update(changes)
    new = model._base_manager.create(**values)
    fields = {f.name for f in model._meta.concrete_fields}
    stamps = {name: getattr(row, name) for name in ("created", "modified") if name in fields}
    model._base_manager.filter(pk=new.pk).update(**stamps)
    return new.pk


def _copy_attached(apps, dropped, kept):
    """Copies the automated comments and tasks of a dropped draft's elements to the matching elements of the kept draft.

    A comment with the same type and body on the counterpart is not copied again. The originals are kept.
    """
    Comment = apps.get_model("vitrina_comments", "Comment")
    Task = apps.get_model("vitrina_tasks", "Task")
    mapping = _counterparts(apps, dropped, kept)
    by_label = {}
    for label, pk in mapping:
        by_label.setdefault(label, []).append(pk)
    comment_map = {}
    for label, ids in sorted(by_label.items()):
        ct_id = _content_type_id(apps, apps.get_model(label))
        for comment in Comment._base_manager.filter(content_type_id=ct_id, object_id__in=ids).order_by("pk"):
            target_label, target_pk = mapping[(label, comment.object_id)]
            target_ct = _content_type_id(apps, apps.get_model(target_label))
            same = Comment._base_manager.filter(
                content_type_id=target_ct, object_id=target_pk, type=comment.type, body=comment.body
            ).first()
            if same:
                comment_map[comment.pk] = same.pk
                continue
            comment_map[comment.pk] = _copy_row(
                Comment,
                comment,
                content_type_id=target_ct,
                object_id=target_pk,
                parent_id=comment_map.get(comment.parent_id, comment.parent_id),
            )
    for task in Task._base_manager.filter(comment_object_id__in=list(comment_map)).order_by("pk"):
        target = comment_map[task.comment_object_id]
        if not Task._base_manager.filter(comment_object_id=target, type=task.type, title=task.title).exists():
            _copy_row(Task, task, comment_object_id=target)


def _delete_version(apps, version_id):
    Version = apps.get_model("vitrina_structure", "Version")
    for model in apps.get_models():
        if model is Version:
            continue
        for field in model._meta.get_fields():
            if field.many_to_one and field.related_model is Version and field.remote_field.on_delete is SET_NULL:
                model._default_manager.filter(**{field.name: version_id}).delete()
    Version.objects.filter(pk=version_id).delete()


def plan_drops(apps, schema_editor):
    """Re-points and rebuilds each kept draft, and returns the (dropped, kept) pairs and the drafts that stop the cleanup."""
    Version = apps.get_model("vitrina_structure", "Version")
    ContentType = apps.get_model("contenttypes", "ContentType")
    drafts = Version.objects.filter(status="DRAFT")
    repeated = list(
        drafts.values_list("dataset_id", flat=True).annotate(n=Count("id")).filter(n__gt=1).order_by("dataset_id")
    )
    report = {"to_drop": [], "blocked": []}
    if not repeated:
        return report
    ids = {
        name: ContentType.objects.get(app_label="vitrina_structure", model=name).pk for name in ("model", "property")
    }
    by_dataset = {}
    for pk, dataset_id, number in drafts.filter(dataset_id__in=repeated).values_list("id", "dataset_id", "version"):
        by_dataset.setdefault(dataset_id, []).append((number or 0, pk))
    for dataset_id, versions in sorted(by_dataset.items()):
        versions.sort()
        kept_pk = versions[-1][1]
        dropped = [pk for _, pk in versions[:-1]]
        _repoint_and_rebuild(apps, kept_pk, dropped[-1], ids)
        for pk in dropped:
            if links := _outside_links(apps, pk):
                report["blocked"].append((dataset_id, pk, links))
            else:
                report["to_drop"].append((pk, kept_pk))
    return report


def backfill_drafts(apps, schema_editor):
    Version = apps.get_model("vitrina_structure", "Version")
    report = plan_drops(apps, schema_editor)
    if report["blocked"]:
        raise RuntimeError(
            f"Spec 6.9 draft cleanup stopped, nothing changed. "
            f"Links from outside point into a dropped draft: {report['blocked']}."
        )
    for dropped, kept in report["to_drop"]:
        _copy_attached(apps, dropped, kept)
        _delete_version(apps, dropped)
    drafts = Version.objects.filter(status="DRAFT")
    drafts.update(draft=True)
    Version.objects.filter(major__isnull=True).update(major=0)
    Version.objects.filter(minor__isnull=True).update(minor=0)
    Version.objects.filter(patch__isnull=True).update(patch=0)


class Migration(migrations.Migration):
    dependencies = [
        ("vitrina_structure", "0024_version_parent_base"),
    ]

    operations = [
        migrations.RunPython(backfill_drafts, migrations.RunPython.noop),
    ]
