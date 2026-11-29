import hashlib

from django.conf import settings
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.urls import reverse
from django.utils.html import format_html_join
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy as _
from django.core.files.base import ContentFile
from django.shortcuts import redirect
from django.views.generic import CreateView

import yaml

from vitrina.api_example.forms import YamlFileUploadForm
from vitrina.api_example.services import get_dataset_models, get_model_props, parse_examples, validate_examples
from vitrina.orgs.services import has_perm, Action
from vitrina.structure.views import DatasetStructureMixin

from ..orgs.models import Representative
from .models import ApiExample


class YamlFileImportView(
    DatasetStructureMixin,
    LoginRequiredMixin,
    PermissionRequiredMixin,
    CreateView,
):
    model = ApiExample
    form_class = YamlFileUploadForm
    template_name = "base_form.html"

    def get_structure_url(self):
        return reverse("dataset-structure-no-version", args=[self.dataset.pk])

    def get(self, request, *args, **kwargs):
        if not settings.IS_DEV_FEATURES_ENABLED:
            return redirect(self.get_structure_url())
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        form = YamlFileUploadForm(dataset=self.dataset)
        return {
            **super().get_context_data(**kwargs),
            "current_title": _("Pavyzdinio failo įkėlimas"),
            "parent_links": {
                reverse("home"): _("Pradžia"),
                reverse("dataset-list"): _("Duomenų ištekliai"),
                reverse("dataset-detail", args=[self.dataset.pk]): self.dataset.title,
                self.get_structure_url(): _("Struktūra"),
            },
            "parent_title": self.dataset.title,
            "parent_url": self.dataset.get_absolute_url(),
            "tabs": "vitrina/datasets/tabs.html",
            "can_view_members": has_perm(
                self.request.user,
                Action.VIEW,
                Representative,
                self.dataset,
            ),
            "code_mirror": True,
            "form": form,
        }

    def has_permission(self):
        return has_perm(
            self.request.user,
            Action.CREATE,
            ApiExample,
        )

    def form_valid(self, form):
        yaml_content = form.cleaned_data["code_field"]
        errors = self.validate_yaml(yaml_content)
        if errors:
            return self.render_to_response(
                self.get_context_data(
                    form=form,
                    alert=True,
                    alert_content=format_html_join(mark_safe("<br>"), "{}", ((error,) for error in errors)),
                )
            )

        file_data_hash = self.generate_file_hash(yaml_content)
        result = self.handle_existing_file(file_data_hash, yaml_content, form)
        if result:
            return self.render_to_response(
                self.get_context_data(form=form, success=True, success_content=_("Atnaujinimas sėkmingas."))
            )
        elif result is False:
            return self.render_to_response(
                self.get_context_data(
                    form=form,
                    alert=True,
                    alert_content=_("Jokių atnaujinimų nepastebėta."),
                )
            )
        else:
            return self.render_to_response(
                self.get_context_data(
                    form=form,
                    success=True,
                    success_content=_("Naujas pavyzdinis failas sėkmingai pridėtas."),
                )
            )

    def validate_yaml(self, yaml_content: str) -> list[str]:
        """Check the YAML against the latest structure version of the dataset."""
        try:
            documents = parse_examples(yaml_content)
        except yaml.YAMLError:
            return [_("Neteisingas YAML failas.")]
        models = get_dataset_models(self.dataset)
        if not models:
            return [_("Duomenų rinkinys neturi struktūros, pagal kurią būtų galima patikrinti pavyzdžius.")]
        return validate_examples(documents, {model.full_name: get_model_props(model) for model in models})

    def generate_file_hash(self, file_content):
        return hashlib.sha256(file_content.encode("utf-8")).hexdigest()

    def handle_existing_file(self, file_data_hash, yaml_content, form):
        current_example = ApiExample.objects.filter(dataset=self.dataset).first()

        if current_example:
            existing_file_hash = self.get_existing_file_hash(current_example)
            if file_data_hash != existing_file_hash:
                return self.update_example_file(current_example, yaml_content)
            else:
                return False
        else:
            self.create_new_example(yaml_content)
            return None

    def get_existing_file_hash(self, example):
        if example.yaml_file:
            if not example.yaml_file.closed:
                example.yaml_file.open("rb")
            existing_file_hash = hashlib.sha256(example.yaml_file.read()).hexdigest()
            example.yaml_file.close()
            return existing_file_hash
        return None

    def update_example_file(self, example, yaml_content):
        file_content = ContentFile(yaml_content.encode("utf-8"), name="example.yaml")
        example.yaml_file.save("example.yaml", file_content, save=True)
        return True

    def create_new_example(self, yaml_content):
        new_example = ApiExample(dataset=self.dataset)
        file_content = ContentFile(yaml_content.encode("utf-8"), name="example.yaml")
        new_example.yaml_file.save("example.yaml", file_content, save=False)
        new_example.save()
