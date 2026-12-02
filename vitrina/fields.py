import pathlib

from typing import Any, Mapping, Sequence
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.forms import (
    TextInput,
    Field,
    FileField,
    ImageField,
    ClearableFileInput,
    CharField,
    Widget,
)
from django.http import QueryDict
from django.utils.datastructures import MultiValueDict
from django.forms.widgets import FILE_INPUT_CONTRADICTION
from django.utils.translation import gettext_lazy as _
from filer.models import Image, File, Folder

from vitrina.helpers import validate_file, validate_schema_file
from vitrina.validators import validate_absolute_uri


class MultipleValueWidget(TextInput):
    def value_from_datadict(self, data, files, name):
        return data.getlist(name)


class MultipleValueField(Field):
    widget = MultipleValueWidget


def clean_int(x):
    try:
        return int(x)
    except ValueError:
        raise ValidationError("Cannot convert to integer: {}".format(repr(x)))


class MultipleIntField(MultipleValueField):
    def clean(self, value):
        return [clean_int(x) for x in value]


class FilerClearableFileInput(ClearableFileInput):
    template_name = "component/clearable_file_input.html"

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        if value is not False and isinstance(value, int):
            value = File.objects.get(pk=value)
        checkbox_name = self.clear_checkbox_name(name)
        checkbox_id = self.clear_checkbox_id(checkbox_name)
        context["widget"].update(
            {
                "checkbox_name": checkbox_name,
                "checkbox_id": checkbox_id,
                "is_initial": self.is_initial(value),
                "input_text": self.input_text,
                "initial_text": self.initial_text,
                "clear_checkbox_label": self.clear_checkbox_label,
                "value": value,
                "file_input_text": _("Pasirinkti failą"),
            }
        )
        return context


def create_filer_file(filer_model, upload: UploadedFile, upload_to: str | None):
    current_folder = None
    if upload_to:
        folders = upload_to.split("/")
        for folder_name in folders:
            current_folder, created = Folder.objects.get_or_create(name=folder_name, parent=current_folder)
    return filer_model.objects.create(file=upload, original_filename=upload.name, folder=current_folder)


class FilerFieldMixin:
    filer_model = None
    upload_validator = staticmethod(validate_file)
    # Set by clean(), read by FilerFormMixin: the new upload, the File the row keeps until save(), Files save() deletes.
    upload = None
    replaced = None
    obsolete = ()

    def __init__(self, *, upload_to=None, **kwargs):
        self.upload_to = upload_to
        super().__init__(**kwargs)

    def clean(self, data, initial=None):
        self.upload = self.replaced = None
        self.obsolete = ()
        file = super().clean(data, initial)

        # False means that field should be cleared
        if file is False:
            self.obsolete = self._initial_files(initial)
            return None

        # if file is int, that means it's already uploaded file,
        # and it points to filer's object id
        elif isinstance(file, int):
            file = self.filer_model.objects.get(pk=file)
            self.upload_validator(file.file)

        elif isinstance(file, UploadedFile):
            self.upload_validator(file)
            # the upload is created in FilerFormMixin.save_files(), after the form is valid (D-079)
            old = self._initial_files(initial)
            self.upload, self.replaced, self.obsolete = file, (old[0] if old else None), old
        return file

    def _initial_files(self, initial) -> tuple:
        if initial and isinstance(initial, int):
            return (self.filer_model.objects.get(pk=initial),)
        return ()

    def create_file(self, upload: UploadedFile):
        return create_filer_file(self.filer_model, upload, self.upload_to)


class FilerFileField(FilerFieldMixin, FileField):
    widget = FilerClearableFileInput
    filer_model = File


class FilerSchemaFileField(FilerFieldMixin, FileField):
    widget = FilerClearableFileInput
    filer_model = File
    upload_validator = staticmethod(validate_schema_file)

    def __init__(self, **kwargs):
        kwargs.setdefault("upload_to", "data/schemas")
        kwargs.setdefault("label", _("Schemos failas"))
        kwargs.setdefault(
            "help_text",
            _("Schemos failas: OpenAPI (.yaml, .yml, .json), JSON Schema (.json), XSD (.xsd) arba WSDL (.wsdl)."),
        )
        kwargs.setdefault("required", False)
        super().__init__(**kwargs)

    def clean(self, data, initial=None):
        # Creates and deletes nothing: SchemaFileFormMixin does the File work after the form is valid (D-079).
        file = super(FilerFieldMixin, self).clean(data, initial)
        if file is False:
            return None
        if isinstance(file, int):
            file = self.filer_model.objects.get(pk=file)
            self.upload_validator(file.file)
        elif isinstance(file, UploadedFile):
            self.upload_validator(file)
        return file


class SchemaFileFormMixin:
    """Forms with a schema_file field: the File work runs in save(), after validation (D-079)."""

    _schema_upload = None
    _old_schema_file = None

    def clean_schema_file(self):
        value = self.cleaned_data.get("schema_file")
        self._old_schema_file = self.instance.schema_file
        if isinstance(value, UploadedFile):
            self._schema_upload = value
            return self._old_schema_file
        return value

    def save(self, commit=True):
        if self._schema_upload is not None:
            self.instance.schema_file = self.fields["schema_file"].create_file(self._schema_upload)
        old = self._old_schema_file
        instance = super().save(commit=commit)
        # With commit=False the caller saves the row later; that save overwrites the SET_NULL of this delete.
        if old is not None and old.pk != instance.schema_file_id:
            old.delete()
        return instance


class FilerImageField(FilerFieldMixin, ImageField):
    widget = FilerClearableFileInput
    filer_model = Image


class FilerFormMixin:
    """Forms with file, image or multi-file fields: the Files are created and replaced after validation (D-079).

    clean() creates and deletes nothing, so a form rejected by another field leaves the Files as they were.
    The upload stays in cleaned_data while the form validates; the model gets the File the row keeps.
    """

    def _post_clean(self):
        uploads = {}
        for name, field in self.fields.items():
            if isinstance(field, FilerFieldMixin) and field.upload is not None and name in self.cleaned_data:
                uploads[name] = self.cleaned_data[name]
                self.cleaned_data[name] = field.replaced
        try:
            super()._post_clean()
        finally:
            self.cleaned_data.update(uploads)

    def save_files(self) -> None:
        """Creates the uploaded Files and puts them in cleaned_data; a second call creates nothing."""
        for name, field in self.fields.items():
            if isinstance(field, MultipleFilerField) and name in self.cleaned_data:
                self.cleaned_data[name] = [
                    field.create_file(item) if isinstance(item, UploadedFile) else item
                    for item in self.cleaned_data[name]
                ]
            elif isinstance(field, FilerFieldMixin) and field.upload is not None:
                new = field.create_file(field.upload)
                field.upload = None
                self.cleaned_data[name] = new
                setattr(self.instance, name, new)

    def save(self, commit=True):
        self.save_files()
        obsolete = [
            file
            for field in self.fields.values()
            if isinstance(field, (FilerFieldMixin, MultipleFilerField))
            for file in field.obsolete
        ]
        instance = super().save(commit=commit)
        for file in obsolete:
            file.delete()
        return instance


class MultipleFileInput(ClearableFileInput):
    allow_multiple_selected = True
    template_name = "component/clearable_multiple_file_input.html"
    input_text = _("Pridėti")

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        checkbox_name = self.clear_checkbox_name(name)
        checkbox_id = self.clear_checkbox_id(checkbox_name)
        context["widget"].update(
            {
                "checkbox_name": checkbox_name,
                "checkbox_id": checkbox_id,
                "is_initial": self.is_initial(value),
                "input_text": self.input_text,
                "initial_text": self.initial_text,
                "clear_checkbox_label": self.clear_checkbox_label,
                "value": self.get_value(value),
            }
        )
        return context

    @staticmethod
    def get_value(value):
        res = []
        if value:
            for val in value:
                if isinstance(val, int):
                    file = File.objects.get(pk=val)
                    res.append(
                        {
                            "value_text": pathlib.Path(file.file.name).name if file.file else "",
                            "url": file.file.url,
                        }
                    )
        return res

    def is_initial(self, value):
        files = []
        if value:
            for val in value:
                if isinstance(val, int):
                    file = File.objects.get(pk=val)
                    files.append(file)
        return all([super(MultipleFileInput, self).is_initial(file) for file in files]) if files else False


class MultipleFilerField(FileField):
    widget = MultipleFileInput
    # Set by clean(): the Files that a clear deletes. Uploads stay as UploadedFile until FilerFormMixin.save().
    obsolete = ()

    def __init__(self, *, upload_to=None, **kwargs):
        self.upload_to = upload_to
        super().__init__(**kwargs)

    def create_file(self, upload: UploadedFile) -> File:
        return create_filer_file(File, upload, self.upload_to)

    def clean(self, data, initial=None):
        self.obsolete = ()
        if isinstance(data, (list, tuple)):
            if initial is None:
                initial = []
            data.extend(initial)
            if data:
                result = [self._clean(d, initial) for d in data]
            else:
                result = []
        else:
            result = [self._clean(data, initial)]
        return [file for file in result if file]

    def _clean(self, data, initial=None):
        file = super().clean(data, initial)
        if file is False:
            if initial and isinstance(initial, list):
                self.obsolete = tuple(File.objects.filter(pk__in=[obj for obj in initial if isinstance(obj, int)]))
            return None
        elif isinstance(file, File):
            validate_file(file.file)
        elif isinstance(file, UploadedFile):
            validate_file(file)
        return file

    def to_python(self, data):
        if isinstance(data, int):
            data = File.objects.get(pk=data)
            data.name = data.original_filename
            return super().to_python(data)
        return super().to_python(data)

    def bound_data(self, data, initial):
        if data in (None, FILE_INPUT_CONTRADICTION):
            return initial
        elif isinstance(data, list) and isinstance(initial, list):
            data.extend(initial)
        return data


class TranslatedFileInput(ClearableFileInput):
    template_name = "component/clearable_file_input.html"
    file_input_text = None

    def __init__(self, file_input_text=None, attrs=None):
        self.file_input_text = file_input_text
        super().__init__(attrs)

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        context["widget"].update(
            {
                "file_input_text": self.file_input_text or _("Pasirinkti failą"),
            }
        )
        return context


class TranslatedFileField(FileField):
    widget = TranslatedFileInput


class DisabledTextInput(TextInput):
    template_name = "component/disabled_text.html"


class DisabledCharField(CharField):
    widget = DisabledTextInput


class URIFormField(CharField):
    # TextInput, not URLInput: Bulma does not support type: 'url'.
    widget = TextInput
    default_validators = [validate_absolute_uri]


class StringListWidget(Widget):
    template_name: str = "component/multi_input.html"
    validation_errors: list[str | None]

    def value_from_datadict(self, data: QueryDict | dict, files: MultiValueDict, name: str) -> list[str]:
        if hasattr(data, "getlist"):
            values = data.getlist(name)
        else:
            raw_value = data.get(name, [])
            if isinstance(raw_value, str):
                values = [raw_value]
            else:
                values = list(raw_value)
        return [value.strip() for value in values if value.strip()]

    def get_context(self, name: str, value: Sequence[str] | None, attrs: Mapping[str, Any] | None) -> dict[str, Any]:
        context = super().get_context(name, value, attrs)
        values = value or []
        validation_errors = getattr(self, "validation_errors", [None for __ in values])
        context["widget"]["rows"] = list(zip(values, validation_errors))
        return context


class StringListField(Field):
    widget = StringListWidget

    def __init__(self, unique: bool = False, *args, **kwargs) -> None:
        self.unique = unique
        super().__init__(*args, **kwargs)

    def to_python(self, value: Sequence[Any] | None) -> list[str]:
        if value is None:
            return []
        return [str(val) for val in value]

    def validate(self, value: list[str]) -> None:
        super().validate(value)
        if self.unique and len(set(value)) != len(value):
            raise ValidationError(_("Reikšmės privalo būti unikalios."))
