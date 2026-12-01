from typing import Any

from django import template
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType
from django.db.models import Q
from django.utils.functional import SimpleLazyObject

from vitrina.comments.forms import CommentForm
from vitrina.comments.models import Comment
from vitrina.comments.services import get_comment_form_class
from vitrina.datasets.models import Dataset, DatasetStructure
from vitrina.projects.models import Project
from vitrina.resources.models import DatasetDistribution
from vitrina.orgs.models import Representative, Organization
from vitrina.orgs.services import has_perm, Action
from vitrina.requests.models import Request, RequestAssignment
from vitrina.structure.element_reads import base_element
from vitrina.structure.element_rows import ModelRow, PropertyRow
from vitrina.structure.models import (
    BaseElement,
    Model,
    ModelElement,
    PropertyElement,
    StructureComment,
    VersionElement,
)


register = template.Library()
assignment_tag = getattr(register, "assignment_tag", register.simple_tag)


@register.inclusion_tag("component/comments.html", takes_context=True)
def comments(context, obj: "Model", user: SimpleLazyObject, is_structure: bool = False) -> dict[str, Any]:
    if isinstance(obj, (ModelRow, PropertyRow)):
        return _element_comments(context, obj, user)
    object_content_type = ContentType.objects.get_for_model(obj)

    query_filters = Q(content_type=object_content_type, object_id=obj.pk)
    if isinstance(obj, Model) and obj.base:
        base_obj = obj.base
        base_content_type = ContentType.objects.get_for_model(base_obj)
        query_filters |= Q(content_type=base_content_type, object_id=base_obj.pk)

    object_comments = Comment.objects.filter(query_filters, parent_id__isnull=True).order_by("-created")

    if is_structure:
        can_manage_structure = has_perm(user, Action.STRUCTURE, Dataset, obj)
        if not can_manage_structure:
            # Structure comments whose element is private or protected (access below public, spec 4.0).
            hidden_rows = VersionElement.objects.filter(
                element_type=ContentType.objects.get_for_model(StructureComment),
                current_id__in=StructureComment.objects.filter(access__in=["private", "protected"]).values("pk"),
            ).values("pk")
            object_comments = object_comments.exclude(
                type=Comment.STRUCTURE,
                element_type=ContentType.objects.get_for_model(VersionElement),
                element_id__in=hidden_rows,
            )

    comment_form_class = get_comment_form_class(obj, user)
    is_opened = obj.is_opened() if hasattr(obj, "is_opened") else None

    comments_array = []
    for comment in object_comments:
        if has_comment_view_perm(comment, obj, user):
            descendants = comment.descendants(include_self=True, permission=True)
            for reply in descendants:
                if has_comment_view_perm(reply, obj, user):
                    reply_form = CommentForm(reply)
                    is_child = reply.parent is not None
                    comments_array.append((reply, reply_form, is_child))

    return {
        "comments": comments_array,
        "user": user,
        "content_type": object_content_type,
        "object": obj,
        "comment_form": comment_form_class(obj, is_opened=is_opened),
        "submit_button_id": "id_submit_button_request" if isinstance(obj, Request) else "id_submit_button",
        "request": context["request"],
    }


def _element_comments(context, row: ModelRow | PropertyRow, user: SimpleLazyObject) -> dict[str, Any]:
    """The comments of a model or property element row, through the element link (D-056, D-058).

    The `STRUCTURE` comments are the ones whose element row has the element's uuid as `parent_uuid`, and for a model with
    a base the ones under its base row. The element's own top-level `USER` and `REQUEST` comments are listed too. The
    comment form posts to `comment` with the element's `VersionElement` row; replies are not offered here.
    """
    version = row.version
    dataset = version.dataset
    parents = [(row.uuid, ModelElement if isinstance(row, ModelRow) else PropertyElement)]
    if isinstance(row, ModelRow) and (base := base_element(version, row.uuid)) is not None:
        base_row = VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(BaseElement),
            current_id=base.pk,
        ).first()
        if base_row is not None:
            parents.append((base_row.uuid, BaseElement))

    parent_filters = Q()
    for parent_uuid, parent_model in parents:
        parent_filters |= Q(
            parent_uuid=parent_uuid, parent_element_type=ContentType.objects.get_for_model(parent_model)
        )
    comment_elements = StructureComment.objects.filter(parent_filters).values("pk")
    element_rows = VersionElement.objects.filter(
        version=version,
        element_type=ContentType.objects.get_for_model(StructureComment),
        current_id__in=comment_elements,
    ).values("pk")
    element_ct = ContentType.objects.get_for_model(VersionElement)
    object_comments = (
        Comment.objects.filter(element_type=element_ct, parent_id__isnull=True)
        .filter(
            Q(type=Comment.STRUCTURE, element_id__in=element_rows)
            | Q(type__in=[Comment.USER, Comment.REQUEST], element_id=row.row.pk)
        )
        .order_by("-created")
    )

    if not has_perm(user, Action.STRUCTURE, Dataset, dataset):
        hidden_rows = VersionElement.objects.filter(
            version=version,
            element_type=ContentType.objects.get_for_model(StructureComment),
            current_id__in=StructureComment.objects.filter(access__in=["private", "protected"]).values("pk"),
        ).values("pk")
        object_comments = object_comments.exclude(type=Comment.STRUCTURE, element_id__in=hidden_rows)

    comments_array = []
    for comment in object_comments:
        if has_comment_view_perm(comment, dataset, user):
            for reply in comment.descendants(include_self=True, permission=True):
                if has_comment_view_perm(reply, dataset, user):
                    comments_array.append((reply, CommentForm(reply), reply.parent is not None))

    element_row = row.row
    return {
        "comments": comments_array,
        "user": user,
        "content_type": element_ct,
        "object": element_row,
        "comment_form": get_comment_form_class(element_row, user)(element_row),
        "no_reply": True,
        "submit_button_id": "id_submit_button",
        "request": context["request"],
    }


@register.inclusion_tag("component/comments.html", takes_context=True)
def external_comments(context, content_type, object_id, user, dataset):
    obj_comments = Comment.objects.filter(
        external_content_type=content_type,
        external_object_id=object_id,
        parent_id__isnull=True,
    ).order_by("-created")
    comments_array = []
    for comment in obj_comments:
        if has_comment_view_perm(comment, dataset, user):
            descendants = comment.descendants(include_self=True, permission=True)
            for reply in descendants:
                if has_comment_view_perm(reply, dataset, user):
                    reply_form = CommentForm(comment, auto_id="id_%s_" + str(comment.id))
                    is_child = reply.parent is not None
                    comments_array.append((reply, reply_form, is_child))
    comment_form_class = get_comment_form_class()
    return {
        "comments": comments_array,
        "user": user,
        "content_type": content_type,
        "object_id": object_id,
        "comment_form": comment_form_class(None, is_opened=dataset.is_opened()),
        "submit_button_id": "id_submit_button",
        "external": True,
        "dataset": dataset,
        "object": dataset,
        "request": context["request"],
    }


def has_comment_view_perm(comment, obj, user):
    parent_comments = comment.ancestors()
    for c in reversed(parent_comments):
        if c.user == user:
            return True
        if not c.is_public and not has_perm(user, Action.COMMENT, obj):
            return False

    if comment.is_public or user == comment.user:
        return True
    else:
        return has_perm(user, Action.COMMENT, obj)


def _own_element_link(comment) -> int | None:
    """The `VersionElement` pk of a comment: its element link, or the row of a form comment (D-056, D-058)."""
    element_ct = ContentType.objects.get_for_model(VersionElement)
    if comment.element_type_id == element_ct.pk and comment.element_id is not None:
        return comment.element_id
    if comment.content_type_id == element_ct.pk:
        return comment.object_id
    return None


def _element_link_id(comment) -> int | None:
    """The element row a comment is shown under. A reply has none of its own: it takes its thread's top comment (D-061)."""
    if (link_id := _own_element_link(comment)) is not None or comment.parent_id is None:
        return link_id
    top = comment
    while top.parent_id is not None:
        top = top.parent
    return _own_element_link(top)


@register.simple_tag
def get_author_name(comment, user):
    if isinstance(user, AnonymousUser):
        return "Sistemos naudotojas"

    if user == comment.user or user.is_superuser:
        return f"{comment.user.first_name} {comment.user.last_name}"

    # vitrina_datasets
    if (
        comment.content_type.model == "dataset"
        and Representative.objects.filter(
            user=user,
            role__in=Representative.COORDINATOR_ROLES + Representative.MANAGER_ROLES,
            content_type=comment.content_type,
            object_id=comment.object_id,
        ).exists()
    ):
        return f"{comment.user.first_name} {comment.user.last_name}"

    # vitrina_datasets
    if comment.content_type.model == "datasetstructure":
        dataset_id = DatasetStructure.objects.values_list("dataset_id", flat=True).get(pk=comment.object_id)
        organization_id = Dataset.objects.values_list("organization_id", flat=True).get(pk=dataset_id)
        if Representative.objects.filter(
            user=user,
            role__in=Representative.COORDINATOR_ROLES + Representative.MANAGER_ROLES,
            content_type=ContentType.objects.get_for_model(Organization),
            object_id=organization_id,
        ).exists():
            return f"{comment.user.first_name} {comment.user.last_name}"

    # vitrina_resources
    if comment.content_type.model == "datasetdistribution":
        dataset_id = DatasetDistribution.objects.values_list("dataset_id", flat=True).get(pk=comment.object_id)
        organization_id = Dataset.objects.values_list("organization_id", flat=True).get(pk=dataset_id)
        if Representative.objects.filter(
            user=user,
            role__in=Representative.COORDINATOR_ROLES + Representative.MANAGER_ROLES,
            content_type=ContentType.objects.get_for_model(Organization),
            object_id=organization_id,
        ).exists():
            return f"{comment.user.first_name} {comment.user.last_name}"

    # vitrina_structure: a model or property, through the element row its comment links to (D-061)
    if comment.content_type.model in ("model", "property", "versionelement"):
        link_id = _element_link_id(comment)
        organization_id = (
            VersionElement.objects.filter(pk=link_id)
            .values_list("version__dataset__organization_id", flat=True)
            .first()
            if link_id is not None
            else None
        )
        if (
            organization_id is not None
            and Representative.objects.filter(
                user=user,
                role__in=Representative.COORDINATOR_ROLES + Representative.MANAGER_ROLES,
                content_type=ContentType.objects.get_for_model(Organization),
                object_id=organization_id,
            ).exists()
        ):
            return f"{comment.user.first_name} {comment.user.last_name}"

    # vitrina_requests
    if comment.content_type.model == "request":
        organization_ids = RequestAssignment.objects.filter(request=comment.object_id).values_list(
            "organization_id", flat=True
        )
        if user.representative_set.filter(
            object_id__in=organization_ids,
            content_type=ContentType.objects.get_for_model(Organization),
        ).exists():
            return f"{comment.user.first_name} {comment.user.last_name}"

    # vitrina_projects
    if comment.content_type.model == "project":
        project = Project.objects.filter(pk=comment.object_id).select_related("user").first()
        organization = project.user.organization if project and project.user else None
        if (
            organization
            and user.representative_set.filter(
                object_id=organization.pk,
                content_type=ContentType.objects.get_for_model(Organization),
            ).exists()
        ):
            return f"{comment.user.first_name} {comment.user.last_name}"

    return "Sistemos naudotojas"
