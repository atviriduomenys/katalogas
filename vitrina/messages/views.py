from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError
from django.db.models import Q
from django.db.models.functions import Lower, Trim
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render, redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic import CreateView
from django.utils.translation import gettext_lazy as _

from vitrina.datasets.models import Dataset
from vitrina.messages.forms import SubscriptionForm
from vitrina.messages.models import Subscription, NewsletterSubscriber, MassMail
from vitrina.orgs.models import Organization, Representative
from vitrina.orgs.services import has_perm, Action
from vitrina.projects.models import Project
from vitrina.users.models import User
from vitrina.helpers import email, get_current_domain


class UnsubscribeView(LoginRequiredMixin, PermissionRequiredMixin, View):
    ct: ContentType | None = None
    obj: None
    user: User

    def has_permission(self):
        if isinstance(self.obj, Dataset):
            return has_perm(self.request.user, Action.VIEW, self.obj)
        elif isinstance(self.obj, Project):
            if self.obj.status == Project.APPROVED or self.obj.user == self.request.user:
                return True
            else:
                return has_perm(
                    self.request.user,
                    Action.UPDATE,
                    self.obj,
                )
        return True

    def dispatch(self, request, *args, **kwargs):
        self.ct = get_object_or_404(ContentType, pk=self.kwargs["content_type_id"])
        self.obj = get_object_or_404(self.ct.model_class(), pk=self.kwargs["obj_id"])
        # FIXME: take user from request.user
        self.user = get_object_or_404(User, pk=self.kwargs["user_id"])

        # FIXME: take userFrom request user
        if request.user.is_authenticated and request.user.pk != self.user.pk:
            messages.error(request, _("Jūs neturit teisės sukurti prenumeratos kitam naudotojui."))
            return redirect(self.obj)
        return super().dispatch(request, *args, **kwargs)

    def post(self, request, content_type_id, obj_id, user_id):
        qs = Subscription.objects.filter(
            content_type=self.ct,
            object_id=self.obj.pk,
            user=self.user,
        )
        if qs.exists():
            qs.delete()
            messages.success(request, _("Sėkmingai atsisakėte prenumeratos."))

        unsubscribe_url = "%s%s" % (
            get_current_domain(self.request),
            self.obj.get_absolute_url(),
        )

        subscribe_url = "%s%s" % (
            get_current_domain(self.request),
            reverse(
                "subscribe-form",
                kwargs={
                    "content_type_id": content_type_id,
                    "obj_id": obj_id,
                    "user_id": user_id,
                },
            ),
        )

        email(
            [self.user.email],
            "newsletter-unsubscribed",
            "vitrina/messages/emails/sub/deleted.md",
            {
                "obj": self.obj,
                "subscribe_url": subscribe_url,
                "unsubscribe_url": unsubscribe_url,
            },
        )

        return HttpResponseRedirect(reverse("user-profile", args=[self.user.pk]) + "#sub")


class SubscribeFormView(LoginRequiredMixin, PermissionRequiredMixin, CreateView):
    model = Subscription
    form_class = SubscriptionForm
    template_name = "vitrina/messages/form.html"

    ct: ContentType | None = None
    obj: None
    user: User

    def has_permission(self):
        if isinstance(self.obj, Organization):
            if self.obj.is_public:
                return True
            return has_perm(self.request.user, Action.VIEW, self.obj)
        elif isinstance(self.obj, Dataset):
            return has_perm(self.request.user, Action.VIEW, self.obj)
        elif isinstance(self.obj, Project):
            if self.obj.status == Project.APPROVED or self.obj.user == self.request.user:
                return True
            else:
                return has_perm(
                    self.request.user,
                    Action.UPDATE,
                    self.obj,
                )
        return True

    def dispatch(self, request, *args, **kwargs):
        self.ct = get_object_or_404(ContentType, pk=self.kwargs["content_type_id"])
        self.obj = get_object_or_404(self.ct.model_class(), pk=self.kwargs["obj_id"])
        # FIXME: take user from request.user
        self.user = get_object_or_404(User, pk=self.kwargs["user_id"])

        # FIXME: take userFrom request user
        if request.user.is_authenticated and request.user.pk != self.user.pk:
            messages.error(request, _("Jūs neturit teisės sukurti prenumeratos kitam naudotojui."))
            return redirect(self.obj)
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context_data = super().get_context_data(**kwargs)
        context_data["current_title"] = _("Prenumeratos kūrimas")
        context_data["object_title"] = self.obj.title
        return context_data

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["ct"] = self.ct
        kwargs["back_url"] = self.obj.get_absolute_url()
        return kwargs

    def form_valid(self, form):
        self.object = form.save(commit=False)
        self.object.content_type = self.ct
        self.object.object_id = self.obj.id
        self.object.user = self.user

        sub_type = self.ct.model.upper()
        if sub_type in dict(Subscription.SUB_TYPE_CHOICES):
            self.object.sub_type = sub_type

        subscribe_url = "%s%s" % (
            get_current_domain(self.request),
            self.obj.get_absolute_url(),
        )
        unsubscribe_url = "%s%s#sub" % (
            get_current_domain(self.request),
            reverse("user-profile", args=[self.user.pk]),
        )
        try:
            self.object.save()
            messages.success(self.request, _("Prenumerata sukurta sėkmingai"))

            email(
                [self.object.user.email],
                "newsletter-subscribed",
                "vitrina/messages/emails/sub/created.md",
                {
                    "obj": self.obj,
                    "subscribe_url": subscribe_url,
                    "unsubscribe_url": unsubscribe_url,
                },
            )
        except IntegrityError:
            existing_subscription = Subscription.objects.filter(
                content_type=self.ct,
                object_id=self.obj.id,
                user=self.user,
            ).first()

            if existing_subscription:
                existing_subscription.delete()
                self.object.save()
                messages.success(
                    self.request,
                    _("Rasta esama šio objekto prenumerata, ji buvo sėkmingai atnaujinta."),
                )
        return HttpResponseRedirect(self.obj.get_absolute_url())


class NewsletterSubscribeView(View):
    def post(self, request, *args, **kwargs):
        email_input = request.POST.get("email", "").strip()

        if not email_input:
            messages.error(request, _("Prašome įvesti el. pašto adresą."))
            return self.redirect_back()

        subscriber, created = NewsletterSubscriber.objects.get_or_create(email=email_input)

        if subscriber.status == NewsletterSubscriber.SUBSCRIBED:
            messages.info(
                request,
                _("Šis el. pašto adresas jau prenumeruoja naujienlaiškį."),
            )
            return self.redirect_back()

        if subscriber.status == NewsletterSubscriber.PENDING and not subscriber.is_confirmation_expired():
            messages.info(request, _("Patvirtinimo nuorodą vis dar galiojanti, patikrinkite el. pašto dežutę."))
            return self.redirect_back()

        subscriber.initiate_subscription()

        confirmation_url = request.build_absolute_uri(
            reverse("newsletter-confirm", kwargs={"token": subscriber.confirmation_token})
        )

        email(
            [subscriber.email],
            "newsletter-confirmation",
            "vitrina/messages/emails/newsletter/confirmation.md",
            {
                "confirmation_url": confirmation_url,
                "expiry_hours": 24,
            },
            override=True,
        )

        messages.success(
            request,
            _("Patvirtinimo nuoroda išsiųsta į jūsų el. paštą. Nuoroda galioja 24 valandas."),
        )

        return self.redirect_back()

    def redirect_back(self):
        referer = self.request.META.get("HTTP_REFERER")
        if referer and url_has_allowed_host_and_scheme:
            return redirect(referer)
        return redirect("/")


class NewsletterConfirmView(View):
    def get(self, request, token):
        try:
            subscriber = get_object_or_404(
                NewsletterSubscriber,
                confirmation_token=token,
                status=NewsletterSubscriber.PENDING,
            )

            if subscriber.is_confirmation_expired():
                messages.error(
                    request,
                    _("Patvirtinimo nuoroda nebegalioja. Prašome užsisakyti prenumeratą iš naujo."),
                )
                return redirect("newsletter-subscribe")

            subscriber.confirm_subscription()

            unsubscribe_url = request.build_absolute_uri(
                reverse(
                    "newsletter-unsubscribe",
                    kwargs={"token": subscriber.unsubscribe_token},
                )
            )

            email(
                [subscriber.email],
                "newsletter-welcome",
                "vitrina/messages/emails/newsletter/welcome.md",
                {
                    "unsubscribe_url": unsubscribe_url,
                },
                override=True,
            )

            messages.success(request, _("Naujienlaiškio prenumerata sėkmingai patvirtinta!"))
            return render(request, "newsletter/confirmed.html")

        except Exception:
            messages.error(request, _("Įvyko klaida patvirtinant prenumeratą."))
            return redirect("/")


class NewsletterUnsubscribeView(View):
    def get(self, request, token):
        subscriber = get_object_or_404(
            NewsletterSubscriber,
            unsubscribe_token=token,
            status=NewsletterSubscriber.SUBSCRIBED,
        )

        return render(request, "newsletter/unsubscribe_confirm.html", {"subscriber": subscriber})

    def post(self, request, token):
        subscriber = get_object_or_404(
            NewsletterSubscriber,
            unsubscribe_token=token,
            status=NewsletterSubscriber.SUBSCRIBED,
        )
        subscriber.unsubscribe()

        return render(request, "newsletter/unsubscribed.html")


class GroupRecipientsView(LoginRequiredMixin, PermissionRequiredMixin, View):
    def has_permission(self):
        user = self.request.user
        return (
            user.is_active
            and user.is_superuser
            or (
                user.is_staff
                and (
                    user.has_perm("vitrina_messages.add_massmail") or user.has_perm("vitrina_messages.change_massmail")
                )
            )
        )

    def get(self, request):
        group = request.GET.get("group")
        recipients = []

        if group == MassMail.ORGANIZATIONS:
            recipients = (
                Organization.objects.filter(email__isnull=False)
                .annotate(normalized_email=Lower(Trim("email")))
                .exclude(normalized_email="")
                .exclude(deleted=True)
                .order_by()
                .values_list("normalized_email", flat=True)
                .distinct()
            )

        elif group == MassMail.COORDINATORS:
            recipients = (
                Representative.objects.filter(email__isnull=False, role__in=Representative.COORDINATOR_ROLES)
                .annotate(normalized_email=Lower(Trim("email")))
                .exclude(normalized_email="")
                .exclude(deleted=True)
                .exclude(organization__deleted=True)
                .exclude(user__deleted=True)
                .values_list("normalized_email", flat=True)
                .distinct()
            )

        elif group == MassMail.REGISTERED_USERS:
            recipients = (
                User.objects.filter(email__isnull=False, is_active=True)
                .annotate(normalized_email=Lower(Trim("email")))
                .exclude(normalized_email="")
                .exclude(deleted=True)
                .values_list("normalized_email", flat=True)
                .distinct()
            )

        elif group == MassMail.SUBSCRIBERS:
            recipients = (
                Subscription.objects.filter(user__email__isnull=False, email_subscribed=True)
                .annotate(normalized_email=Lower(Trim("user__email")))
                .exclude(normalized_email="")
                .exclude(user__deleted=True)
                .values_list("normalized_email", flat=True)
                .distinct()
            )

        elif group == MassMail.OPEN_DATA_COORDINATORS:
            recipients = (
                Representative.objects.filter(email__isnull=False, role=Representative.OPEN_DATA_COORDINATOR)
                .annotate(normalized_email=Lower(Trim("email")))
                .exclude(normalized_email="")
                .exclude(deleted=True)
                .exclude(organization__deleted=True)
                .exclude(user__deleted=True)
                .values_list("normalized_email", flat=True)
                .distinct()
            )

        elif group == MassMail.OPEN_DATA_COORDINATORS_AND_MANAGERS:
            recipients = (
                Representative.objects.filter(
                    Q(email__isnull=False)
                    & Q(Q(role=Representative.OPEN_DATA_COORDINATOR) | Q(role=Representative.OPEN_DATA_MANAGER))
                )
                .annotate(normalized_email=Lower(Trim("email")))
                .exclude(normalized_email="")
                .exclude(deleted=True)
                .exclude(organization__deleted=True)
                .exclude(user__deleted=True)
                .values_list("normalized_email", flat=True)
                .distinct()
            )

        elif group == MassMail.RESOURCE_COORDINATORS:
            recipients = (
                Representative.objects.filter(email__isnull=False, role=Representative.RESOURCE_COORDINATOR)
                .annotate(normalized_email=Lower(Trim("email")))
                .exclude(normalized_email="")
                .exclude(deleted=True)
                .exclude(organization__deleted=True)
                .exclude(user__deleted=True)
                .values_list("normalized_email", flat=True)
                .distinct()
            )

        elif group == MassMail.RESOURCE_COORDINATORS_AND_MANAGERS:
            recipients = (
                Representative.objects.filter(
                    Q(email__isnull=False)
                    & Q(Q(role=Representative.RESOURCE_COORDINATOR) | Q(role=Representative.RESOURCE_MANAGER))
                )
                .annotate(normalized_email=Lower(Trim("email")))
                .exclude(normalized_email="")
                .exclude(deleted=True)
                .exclude(organization__deleted=True)
                .exclude(user__deleted=True)
                .values_list("normalized_email", flat=True)
                .distinct()
            )

        return JsonResponse({"recipients": list(recipients)})
