from typing import Any

from django.db import models, transaction
from django.utils import timezone
from functools import cached_property

from vitrina.models import UUIDBaseModel
from django.utils.text import slugify
from vitrina.uapi import AgentType, ChangedBy, ChangeType, PossibleResults, HTTPMethods, Environment
from vitrina.uapi.utils.utils import generate_agent_uri
from django.utils.translation import gettext_lazy as _


AGENT_CODENAME_CONSTRAINT = "unique_name_and_organization_for_not_archived_agents"


class NotArchivedAgentQueryset(models.QuerySet["Agent"]):
    def not_archived(self) -> models.QuerySet:
        return self.filter(is_archived=False)


class Agent(UUIDBaseModel):
    title = models.CharField(
        verbose_name=_("Pavadinimas"),
        max_length=255,
        help_text=_("Nurodomas Agento pavadinimas."),
    )
    codename = models.CharField(
        verbose_name=_("Kodinis pavadinimas"),
        max_length=255,
        blank=True,
        help_text=_("Nurodomas Agento kodinis pavadinimas."),
    )
    object_type = models.CharField(
        verbose_name=_("Rūšis"),
        max_length=64,
        choices=AgentType.choices,
        default=AgentType.SPINTA,
        help_text=_('Nurodoma Agento rūšis t.y. ar bus naudojama "Spinta" ar kitas sprendimas.'),
    )
    is_archived = models.BooleanField(
        verbose_name=_("Agentas archyvuotas"),
        default=False,
        help_text=_(
            "Nurodo ar Agentas yra archyvuotas. Archyvuoti agentai nėra pasiekiami įprastiems platformos vartotojams"
        ),
    )
    organization = models.ForeignKey(
        "vitrina_orgs.Organization",
        verbose_name=_("Organizacija"),
        on_delete=models.CASCADE,
        help_text=_("Nurodoma organizacija, kuriai priskirtas Agentas."),
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["codename", "organization"],
                condition=models.Q(is_archived=False),
                name=AGENT_CODENAME_CONSTRAINT,
            )
        ]

    def save(self, *args, **kwargs) -> None:
        with transaction.atomic():
            self.codename = self.get_codename(self.title)

            if (update_fields := kwargs.get("update_fields")) and "title" in update_fields:
                kwargs["update_fields"] = set(update_fields) | {"codename"}

            super().save(*args, **kwargs)

            if self.is_archived:
                # Using loop and .save() on each instance so that django-reversion can pick it up.
                for service in self.services.only("pk", "agent"):
                    service.agent = None
                    service.save(update_fields=["agent"])

    def __str__(self) -> str:
        return f"{self.title} ({self.codename})"

    @staticmethod
    def get_codename(title: str) -> str:
        return slugify(title).replace("-", "_")

    @cached_property
    def missing_environments(self) -> list[Environment]:
        existing = self.environments.not_archived().values_list("environment", flat=True).distinct()

        return [env for env in Environment if env not in existing]

    objects = NotArchivedAgentQueryset.as_manager()


class NotArchivedAgentEnvQueryset(models.QuerySet["AgentEnvironment"]):
    def not_archived(self) -> models.QuerySet:
        not_archived_agent_ids = Agent.objects.not_archived().values_list("pk", flat=True)
        return self.filter(is_archived=False, agent_id__in=not_archived_agent_ids)


class AgentEnvironment(UUIDBaseModel):
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, verbose_name=_("Agentas"), related_name="environments")
    synchronized_at = models.DateTimeField(
        verbose_name=_("Paskutinės sinchronizacijos data"),
        blank=True,
        null=True,
        help_text=_("Nurodoma data, kada paskutinį kartą buvo bandyta vykdyti sinchronizaciją."),
    )
    is_last_sync_successful = models.BooleanField(
        verbose_name=_("Ar paskutinė sinchronizacija įvyko sėkmingai?"),
        blank=True,
        null=True,
        help_text=_("Nurodoma, ar paskutinė sinchronizacija įvyko sėkmingai t.y. jos metu nekilo klaidų."),
    )
    is_open_data_published = models.BooleanField(
        verbose_name=_("Atviri duomenys publikuojami Saugykloje"),
        default=False,
        help_text=_(
            "Nurodo, ar agento aplinka papildomai publikuoja `access=open` duomenis į atvirų duomenų Saugyklą."
        ),
    )
    open_data_publish_url = models.URLField(
        _("Atvirų duomenų publikavimo nuoroda"),
        max_length=1024,
        blank=True,
        default="https://get.data.gov.lt/",
        help_text=_("Nuoroda, kur turėtų būti publikuojami atviri duomenys."),
    )
    uri = models.CharField(
        verbose_name=_("Agento identifikatorius"),
        max_length=255,
        unique=True,
        editable=False,
        default=generate_agent_uri,
        help_text=_(
            "Agento aplinkos identifikatorius, sugeneruojamas sukuriant aplinką. "
            "Naudojamas kaip prieigos rakto `aud` reikšmė."
        ),
    )
    oauth_client_id = models.CharField(
        verbose_name=_("Autorizacijos kliento identifikatorius"),
        max_length=255,
        blank=True,
        help_text=_("Jei kliento identifikatorius egzistuoja - agentas gali vykdyti užklausas į katalogą."),
    )
    environment = models.CharField(
        verbose_name=_("Aplinka"),
        max_length=32,
        choices=Environment.choices,
        default=Environment.DEVELOPMENT,
        help_text=_("Aplinka, kurioje diegiamas fizinis agentas."),
    )
    auth_server_url = models.URLField(
        verbose_name=_("Autorizacijos serverio adresas"),
        max_length=255,
        blank=True,
        help_text=_("Nurodomas autorizacijos serverio adresas."),
    )
    api_gate_server_url = models.URLField(
        verbose_name=_("API vartų serverio adresas"),
        max_length=255,
        blank=True,
        help_text=_("Nurodomas API vartų serverio adresas."),
    )
    agent_address = models.URLField(
        verbose_name=_("Agento adresas"),
        max_length=255,
        help_text=_(
            "Jei yra nurodytas vartų adresas, tada agento adresas yra vidinis adresas, kurį mato API vartai. Jei API vartai nenurodyti, tada yra nurodomas išorinis agento adresas"
        ),
    )
    is_enabled = models.BooleanField(
        verbose_name=_("Agento aplinka įjungta"),
        default=False,
        help_text=_("Nurodoma, ar Agento aplinka yra įjungta ar išjungta."),
    )
    is_archived = models.BooleanField(
        verbose_name=_("Agento aplinka archyvuota"),
        default=False,
        help_text=_(
            "Nurodo ar Agento aplinka yra archyvuota. Archyvuotos aplinkos nėra pasiekiamos įprastiems platformos vartotojams."
        ),
    )

    def __str__(self) -> str:
        return f"{self.agent.title} - {self.get_environment_display()}"

    objects = NotArchivedAgentEnvQueryset.as_manager()


class VisibleRequestHistoryQueryset(models.QuerySet["RequestHistory"]):
    def visible(self) -> models.QuerySet:
        not_archived_env_ids = AgentEnvironment.objects.not_archived().values_list("pk", flat=True)
        return self.filter(agent_environment_id__in=not_archived_env_ids)


class RequestHistory(UUIDBaseModel):
    agent_environment = models.ForeignKey(
        "vitrina_uapi.AgentEnvironment",
        on_delete=models.CASCADE,
        verbose_name=_("Agento aplinka"),
        related_name="requesthistory",
    )
    endpoint = models.CharField(max_length=255, verbose_name=_("API galinis taškas"))
    method = models.CharField(max_length=10, choices=HTTPMethods.choices, verbose_name=_("HTTP metodas"))
    http_result = models.IntegerField(verbose_name=_("HTTP rezultatas"))
    result = models.CharField(max_length=30, choices=PossibleResults.choices, verbose_name=_("Rezultatas"))
    details = models.TextField(blank=True, null=True, verbose_name=_("Informacija"))
    error = models.TextField(blank=True, null=True, verbose_name=_("Klaida"))

    class Meta:
        verbose_name = _("Užklausų istorija")
        verbose_name_plural = _("Užklausų istorijos")

    objects = VisibleRequestHistoryQueryset.as_manager()


class RequestHistoryChanges(UUIDBaseModel):
    request_history = models.ForeignKey(
        "RequestHistory", on_delete=models.CASCADE, related_name="changes", verbose_name=_("Užklausų istorija")
    )
    element = models.ForeignKey(
        "vitrina_structure.VersionElement",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        verbose_name=_("Elementas"),
    )
    changed_by = models.CharField(max_length=255, choices=ChangedBy.choices, verbose_name=_("Pakeitimo autorius"))
    change_type = models.CharField(max_length=255, choices=ChangeType.choices, verbose_name=_("Pakeitimo tipas"))

    class Meta:
        verbose_name = _("Užklausų istorijos pakeitimas")
        verbose_name_plural = _("Užklausų istorijos pakeitimai")


class DeploymentImmutableError(Exception):
    """A deployment is written once: the document it stores is what was deployed."""


class DeploymentQueryset(models.QuerySet["Deployment"]):
    def update(self, **kwargs: Any) -> int:
        raise DeploymentImmutableError("A deployment cannot be updated.")

    def last_for_environment(self, environment: "AgentEnvironment | int") -> "Deployment | None":
        return self.filter(environment=environment).order_by("-deployed", "-created_at").first()


class Deployment(UUIDBaseModel):
    environment = models.ForeignKey(
        AgentEnvironment,
        on_delete=models.CASCADE,
        verbose_name=_("Agento aplinka"),
        related_name="deployments",
    )
    deployed = models.DateTimeField(verbose_name=_("Diegimo data"), default=timezone.now)
    user = models.ForeignKey(
        "vitrina_users.User",
        on_delete=models.PROTECT,
        verbose_name=_("Vartotojas"),
        related_name="deployments",
    )
    document = models.JSONField(verbose_name=_("Dokumentas"), help_text=_("Sujungtas diegiamas dokumentas."))

    class Meta:
        verbose_name = _("Diegimas")
        verbose_name_plural = _("Diegimai")

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise DeploymentImmutableError("A deployment cannot be updated.")
        super().save(*args, **kwargs)

    objects = DeploymentQueryset.as_manager()


class DeploymentItem(UUIDBaseModel):
    deployment = models.ForeignKey(
        Deployment,
        on_delete=models.CASCADE,
        verbose_name=_("Diegimas"),
        related_name="items",
    )
    service = models.ForeignKey(
        "vitrina_datasets.Dataset",
        on_delete=models.PROTECT,
        verbose_name=_("Duomenų paslauga"),
        related_name="deployment_items",
    )
    # Its MAJOR is the picked MAJOR of the service.
    version = models.ForeignKey(
        "vitrina_structure.Version",
        on_delete=models.PROTECT,
        verbose_name=_("Versija"),
        related_name="deployment_items",
    )

    class Meta:
        verbose_name = _("Diegimo elementas")
        verbose_name_plural = _("Diegimo elementai")
        constraints = [
            models.UniqueConstraint(
                fields=["deployment", "service", "version"],
                name="unique_deployment_service_version",
            )
        ]
