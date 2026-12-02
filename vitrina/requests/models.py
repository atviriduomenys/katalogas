from django.utils import timezone
from django.contrib.contenttypes.fields import GenericForeignKey
from parler.models import TranslatedFields, TranslatableModel
from django.db import models
from django.urls import reverse
from django.utils.translation import gettext_lazy as _
from django.contrib.contenttypes.models import ContentType

from vitrina.orgs.models import Organization
from vitrina.requests.managers import PublicRequestManager
from vitrina.users.models import User
from vitrina.datasets.models import Dataset


CREATED = "CREATED"
REJECTED = "REJECTED"
APPROVED = "APPROVED"
EDITED = "EDITED"
STATUS_CHANGED = "STATUS_CHANGED"
ASSIGNED = "ASSIGNED"
REQUEST_HISTORY_STATUSES = {
    CREATED: _("Sukurta"),
    REJECTED: _("Atmesta"),
    APPROVED: _("Patvirtinta"),
    EDITED: _("Redaguota"),
    STATUS_CHANGED: _("Pakeistas statusas"),
    ASSIGNED: _("Priskirta"),
}


class Request(TranslatableModel):
    # TODO: https://github.com/atviriduomenys/katalogas/issues/59
    CREATED = "CREATED"
    REJECTED = "REJECTED"
    OPENED = "OPENED"
    ANSWERED = "ANSWERED"
    PLANNED = "PLANNED"
    APPROVED = "APPROVED"
    IN_PROGRESS = "IN_PROGRESS"
    STATUSES = (
        (CREATED, _("Pateiktas")),
        (REJECTED, _("Atmestas")),
        (OPENED, _("Įvykdytas")),
        (ANSWERED, _("Atsakytas")),
        (PLANNED, _("Suplanuotas")),
        (APPROVED, _("Įvertintas")),
        (IN_PROGRESS, _("Vertinamas")),
    )
    FILTER_STATUSES = {
        CREATED: _("Pateiktas"),
        REJECTED: _("Atmestas"),
        OPENED: _("Įvykdytas"),
        ANSWERED: _("Atsakytas"),
        PLANNED: _("Suplanuotas"),
        APPROVED: _("Įvertintas"),
        IN_PROGRESS: _("Vertinamas"),
    }

    EDITED = "EDITED"
    STATUS_CHANGED = "STATUS_CHANGED"
    ASSIGNED = "ASSIGNED"
    DELETED = "DELETED"
    HISTORY_MESSAGES = {
        CREATED: _("Sukurta"),
        REJECTED: _("Atmesta"),
        APPROVED: _("Patvirtinta"),
        EDITED: _("Redaguota"),
        STATUS_CHANGED: _("Pakeistas statusas"),
        ASSIGNED: _("Priskirta"),
        DELETED: _("Ištrinta"),
    }

    created = models.DateTimeField(blank=True, null=True, auto_now_add=True)
    modified = models.DateTimeField(blank=True, null=True, auto_now=True)
    version = models.IntegerField(default=1)
    deleted = models.BooleanField(blank=True, null=True)
    deleted_on = models.DateTimeField(blank=True, null=True)

    comment = models.TextField(blank=True, null=True)
    dataset = models.ForeignKey(Dataset, models.SET_NULL, blank=True, null=True, related_name="dataset_request")
    format = models.CharField(max_length=255, blank=True, null=True)
    is_existing = models.BooleanField(default=True)
    notes = models.TextField(blank=True, null=True)
    periodicity = models.CharField(max_length=255, blank=True, null=True)
    planned_opening_date = models.DateField(blank=True, null=True)
    purpose = models.CharField(max_length=255, blank=True, null=True)
    slug = models.CharField(unique=True, max_length=255, blank=True, null=True)
    status = models.CharField(max_length=255, choices=STATUSES, blank=True, null=True)
    uuid = models.CharField(unique=True, max_length=36, blank=True, null=True)
    user = models.ForeignKey(User, models.PROTECT, blank=True, null=True)
    changes = models.CharField(max_length=255, blank=True, null=True)
    is_public = models.BooleanField(default=True)
    structure_data = models.TextField(blank=True, null=True)
    structure_filename = models.CharField(max_length=255, blank=True, null=True)
    organizations = models.ManyToManyField(Organization)
    translations = TranslatedFields(
        title=models.TextField(
            verbose_name=_("Pavadinimas"),
            blank=True,
            help_text=_("Poreikiui suteiktas pavadinimas."),
        ),
        description=models.TextField(
            verbose_name=_("Aprašymas"),
            blank=True,
            help_text=_("Laisvo teksto aprašas laisvos formos tekstu."),
        ),
    )

    objects = models.Manager()
    public = PublicRequestManager()

    class Meta:
        db_table = "request"
        verbose_name = _("Prašymas")
        verbose_name_plural = _("Prašymai")

    def __str__(self):
        return self.safe_translation_getter("title", language_code=self.get_current_language())

    def get_absolute_url(self):
        return reverse("request-detail", kwargs={"pk": self.pk})

    def get_acl_parents(self):
        parents = [self]
        for org in self.requestassignment_set.all():
            parents.extend(org.organization.get_acl_parents())
        return parents

    def get_plan_title(self):
        if self.requestobject_set.filter(
            external_object_id__isnull=False,
            external_content_type__isnull=False,
        ).exists():
            return _("Klaidų duomenyse pataisymas")
        return _("Duomenų rinkinio papildymas")

    def is_not_closed(self):
        return self.status != self.REJECTED and self.status != self.OPENED

    def jurisdiction(self):
        jurisdictions = []
        for item in self.requestassignment_set.all():
            jurisdictions.append(item.organization.jurisdiction.pk)
        return jurisdictions

    def dataset_statuses(self):
        statuses = []
        dataset_ids = [
            ro.object_id
            for ro in RequestObject.objects.filter(
                request_id=self.pk,
                content_type=ContentType.objects.get_for_model(Dataset),
            )
        ]
        for dataset_id in dataset_ids:
            dataset = Dataset.objects.filter(id=dataset_id).first()
            if dataset and dataset.status not in statuses:
                statuses.append(dataset.status)
        return statuses

    def dataset_organizations(self):
        orgs = []
        dataset_ids = [
            ro.object_id
            for ro in RequestObject.objects.filter(
                request_id=self.pk,
                content_type=ContentType.objects.get_for_model(Dataset),
            )
        ]
        for dataset_id in dataset_ids:
            dataset = Dataset.objects.filter(id=dataset_id).first()
            if dataset and dataset.organization and dataset.organization not in orgs:
                orgs.append(dataset.organization.pk)
        return orgs

    def dataset_categories(self):
        cats = []
        dataset_ids = [
            ro.object_id
            for ro in RequestObject.objects.filter(
                request_id=self.pk,
                content_type=ContentType.objects.get_for_model(Dataset),
            )
        ]
        for dataset_id in dataset_ids:
            dataset = Dataset.objects.filter(id=dataset_id).first()
            if dataset and dataset.category not in cats:
                cats.append(dataset.category)
        return cats

    def dataset_parent_categories(self):
        cats = []
        dataset_ids = [
            ro.object_id
            for ro in RequestObject.objects.filter(
                request_id=self.pk,
                content_type=ContentType.objects.get_for_model(Dataset),
            )
        ]
        for dataset_id in dataset_ids:
            dataset = Dataset.objects.filter(id=dataset_id).first()
            if dataset:
                for category in dataset.parent_category():
                    if category not in cats:
                        cats.append(category)
        return cats

    def dataset_group_list(self):
        groups = []
        dataset_ids = [
            ro.object_id
            for ro in RequestObject.objects.filter(
                request_id=self.pk,
                content_type=ContentType.objects.get_for_model(Dataset),
            )
        ]
        for dataset_id in dataset_ids:
            dataset = Dataset.objects.filter(id=dataset_id).first()
            if dataset:
                for group in dataset.get_group_list():
                    if group not in groups:
                        groups.append(group)
        return groups

    def dataset_get_tag_list(self):
        tags = []
        dataset_ids = [
            ro.object_id
            for ro in RequestObject.objects.filter(
                request_id=self.pk,
                content_type=ContentType.objects.get_for_model(Dataset),
            )
        ]
        for dataset_id in dataset_ids:
            dataset = Dataset.objects.filter(id=dataset_id).first()
            if dataset:
                for tag in dataset.get_tag_list():
                    if tag not in tags:
                        tags.append(tag)
        return tags

    def get_organization_titles(self):
        return list(self.requestassignment_set.values_list("organization__title", flat=True))

    @staticmethod
    def statuses_ordered(facet):
        order = {
            Request.CREATED: 1,
            Request.APPROVED: 2,
            Request.ANSWERED: 3,
            Request.REJECTED: 4,
            Request.PLANNED: 5,
            Request.OPENED: 6,
        }
        if facet:
            facet = sorted(facet, key=lambda item: order.get(item[0], 0))
        return facet


# TODO: https://github.com/atviriduomenys/katalogas/issues/59
class RequestEvent(models.Model):
    created = models.DateTimeField(blank=True, null=True, auto_now_add=True)
    deleted = models.BooleanField(blank=True, null=True)
    deleted_on = models.DateTimeField(blank=True, null=True)
    modified = models.DateTimeField(blank=True, null=True, auto_now=True)
    version = models.IntegerField()
    comment = models.TextField(blank=True, null=True)
    meta = models.TextField(blank=True, null=True)
    type = models.CharField(max_length=255, blank=True, null=True)
    request = models.ForeignKey(Request, models.CASCADE, blank=True, null=True)

    class Meta:
        managed = True
        db_table = "request_event"


# TODO: https://github.com/atviriduomenys/katalogas/issues/14
class RequestStructure(models.Model):
    created = models.DateTimeField(blank=True, null=True, auto_now_add=True)
    modified = models.DateTimeField(blank=True, null=True, auto_now=True)
    version = models.IntegerField()
    data_notes = models.CharField(max_length=255, blank=True, null=True)
    data_title = models.CharField(max_length=255, blank=True, null=True)
    data_type = models.CharField(max_length=255, blank=True, null=True)
    dictionary_title = models.CharField(max_length=255, blank=True, null=True)
    request_id = models.BigIntegerField(blank=True, null=True)
    deleted = models.BooleanField(blank=True, null=True)
    deleted_on = models.DateTimeField(blank=True, null=True)

    class Meta:
        managed = True
        db_table = "request_structure"


class RequestObject(models.Model):
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, null=True)
    object_id = models.PositiveIntegerField(null=True)
    content_object = GenericForeignKey("content_type", "object_id")
    # The element uuid of a model or property request (D-036): the key the request reads take.
    element_uuid = models.CharField(max_length=255, blank=True, null=True, db_index=True)
    request = models.ForeignKey(Request, on_delete=models.CASCADE)

    external_object_id = models.CharField(max_length=255, blank=True, null=True)
    external_content_type = models.CharField(max_length=255, blank=True, null=True)


class RequestAssignment(models.Model):
    organization = models.ForeignKey(Organization, models.PROTECT, db_column="organization", blank=True, null=True)
    request = models.ForeignKey(Request, models.CASCADE, db_column="request", blank=True, null=True)
    status = models.CharField(max_length=255, choices=Request.STATUSES, blank=True, null=True)
    created = models.DateTimeField(blank=True, null=True, auto_now_add=True)

    class Meta:
        db_table = "request_assignment"
        unique_together = (("organization", "request"),)

    def __str__(self):
        return self.organization.__str__()

    @property
    def display_status(self):
        for status in Request.STATUSES:
            if status[0] == self.status:
                return status[1]

    @property
    def display_date(self):
        from vitrina.comments.models import Comment

        latest_status_comment = (
            Comment.objects.filter(
                content_type=ContentType.objects.get_for_model(RequestAssignment),
                object_id=self.pk,
            )
            .order_by("-created")
            .first()
        )
        return latest_status_comment.created if latest_status_comment else self.created

    def get_acl_parents(self):
        return self.organization.get_acl_parents()


class RequestEscalation(models.Model):
    LEVEL_MANAGER = 0
    LEVEL_COORDINATOR = 1
    LEVEL_ORGANIZATION = 2

    LEVEL_CHOICES = [
        (LEVEL_MANAGER, _("Duomenų tvarkytojas")),
        (LEVEL_COORDINATOR, _("Organizacijos koordinatorius")),
        (LEVEL_ORGANIZATION, _("Organizacija")),
    ]

    STOP_REASON_RESPONDED = "RESPONDED"
    STOP_REASON_MANUAL = "MANUAL"
    STOP_REASON_MAX_LEVEL = "MAX_LEVEL"

    STOP_REASON_CHOICES = [
        (STOP_REASON_RESPONDED, _("Atsakymas gautas iš tvarkytojų/koordinatorių.")),
        (STOP_REASON_MANUAL, _("Sustabdyta rankiniu būdu.")),
        (STOP_REASON_MAX_LEVEL, _("Pasiektas maksimalus eskalacijos lygis.")),
    ]

    request = models.OneToOneField(
        "Request",
        on_delete=models.CASCADE,
        related_name="escalation",
    )

    escalation_level = models.IntegerField(
        default=LEVEL_MANAGER,
        choices=LEVEL_CHOICES,
    )

    last_escalation_sent = models.DateTimeField()

    recipients_at_current_level = models.JSONField(default=list)

    is_active = models.BooleanField(
        default=True,
    )

    manually_stopped = models.BooleanField(
        default=False,
    )

    stopped_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    stopped_reason = models.CharField(
        max_length=20,
        blank=True,
        choices=STOP_REASON_CHOICES,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "request_escalation"
        verbose_name = _("Poreikio eskalacija")
        verbose_name_plural = _("Poreikių eskalacija")
        ordering = ["-created_at"]

    def __str__(self):
        return f"Eskalacija poreikiui #{self.request.pk} - Lygis {self.escalation_level}"

    def stop_escalation(self, reason):
        self.is_active = False
        self.stopped_at = timezone.now()
        self.stopped_reason = reason

        if reason == self.STOP_REASON_MANUAL:
            self.manually_stopped = True

        self.save()

    def can_escalate_further(self):
        return self.escalation_level < self.LEVEL_ORGANIZATION

    def get_level_display_name(self):
        return dict(self.LEVEL_CHOICES).get(self.escalation_level, _("Nežinoma"))
