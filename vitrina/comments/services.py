from typing import Type

from django.db import models

from vitrina.comments.forms import (
    DatasetCommentForm,
    RequestCommentForm,
    CommentForm,
    RegisterRequestForm,
)
from vitrina.datasets.models import Dataset, DatasetStructure
from vitrina.orgs.services import has_perm, Action
from vitrina.projects.models import Project
from vitrina.projects.services import visible_projects_filter
from vitrina.requests.models import Request
from vitrina.resources.models import DatasetDistribution
from vitrina.structure.element_reads import is_request_row
from vitrina.structure.models import Property, Model, VersionElement
from vitrina.tasks.models import Task
from vitrina.tasks.services import get_active_tasks
from vitrina.users.models import User


def get_comment_form_class(obj: models.Model = None, user: User = None) -> Type:
    if isinstance(obj, Dataset):
        return DatasetCommentForm
    elif isinstance(obj, Request) and has_perm(user, Action.COMMENT, obj):
        return RequestCommentForm
    elif isinstance(obj, (Property, Model, VersionElement)) or obj is None:
        return RegisterRequestForm
    return CommentForm


def has_comment_permission(obj: models.Model = None, user: User = None) -> bool:
    if isinstance(obj, (Dataset, Model, Property, DatasetStructure, DatasetDistribution)):
        if isinstance(obj, (Model, DatasetStructure, DatasetDistribution)):
            dataset = obj.dataset
        elif isinstance(obj, Property):
            dataset = obj.model.dataset
        else:
            dataset = obj

        return has_perm(user, Action.VIEW, dataset)

    elif isinstance(obj, Task):
        user_tasks = get_active_tasks(user, all_tasks=True)
        return user_tasks.filter(pk=obj.pk).exists()

    elif isinstance(obj, VersionElement):
        return is_request_row(obj) and has_perm(user, Action.VIEW, obj.version.dataset)

    elif isinstance(obj, Request):
        return True

    elif isinstance(obj, Project):
        return Project.objects.filter(pk=obj.pk).filter(visible_projects_filter(user)).exists()

    return False
