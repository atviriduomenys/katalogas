import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType
from django.utils import translation
from django.utils.html import escape

from vitrina.comments.factories import CommentFactory
from vitrina.comments.models import Comment
from vitrina.datasets.factories import DatasetFactory, DatasetStructureFactory
from vitrina.datasets.models import Dataset, DatasetStructure
from vitrina.orgs.factories import OrganizationFactory
from vitrina.orgs.models import Organization
from vitrina.projects.factories import ProjectFactory
from vitrina.projects.models import Project
from vitrina.requests.factories import RequestFactory
from vitrina.requests.models import Request
from vitrina.resources.factories import DatasetDistributionFactory
from vitrina.resources.models import DatasetDistribution
from vitrina.plans.factories import PlanFactory
from vitrina.structure import VersionStatus
from vitrina.structure.factories import ModelFactory, VersionFactory
from vitrina.structure.models import Metadata, StructureComment, VersionElement
from vitrina.templatetags import comment_tags
from tests.structure.test_element_rows import add_element

XSS_PAYLOAD = "<script>alert('xss')</script>"
COMMENT_UUID = "5c1e0a8e-4444-4a6b-8f7a-000000000001"


@pytest.mark.django_db
class TestCommentBodyTextXSS:
    def test_plan_body_text_escapes_plan_title(self):
        plan = PlanFactory(title=XSS_PAYLOAD)
        comment = CommentFactory(type=Comment.PLAN, rel_content_object=plan)

        result = comment.body_text()

        assert XSS_PAYLOAD not in str(result)
        assert escape(XSS_PAYLOAD) in str(result)

    def test_structure_body_text_escapes_content_object(self):
        org = OrganizationFactory(title=XSS_PAYLOAD)
        content_type = ContentType.objects.get_for_model(org)
        comment = CommentFactory(
            type=Comment.STRUCTURE,
            content_type=content_type,
            object_id=org.pk,
        )

        result = comment.body_text()

        assert XSS_PAYLOAD not in str(result)
        assert escape(XSS_PAYLOAD) in str(result)


@pytest.mark.django_db
def test_structure_comment_reads_prepare_and_uri_from_its_element_row():
    version = VersionFactory(dataset=DatasetFactory(), draft=True, status=VersionStatus.DRAFT)
    element = StructureComment.objects.create(
        uuid=COMMENT_UUID, uri="http://example.com/c", prepare='update(property: "id", type: "")'
    )
    row = add_element(version, element, COMMENT_UUID)
    comment = CommentFactory(
        type=Comment.STRUCTURE,
        element_type=ContentType.objects.get_for_model(VersionElement),
        element_id=row.pk,
    )

    assert not Metadata.objects.filter(content_type=ContentType.objects.get_for_model(Comment)).exists()
    assert comment.prepare == 'update(property: "id", type: "")'
    assert comment.uri == "http://example.com/c"


def _structure_comment_of(model, version, access: str, uuid_: str) -> Comment:
    element = StructureComment.objects.create(uuid=uuid_, access=access, prepare="")
    row = add_element(version, element, uuid_)
    return CommentFactory(
        type=Comment.STRUCTURE,
        content_type=ContentType.objects.get_for_model(model),
        object_id=model.pk,
        element_type=ContentType.objects.get_for_model(VersionElement),
        element_id=row.pk,
    )


@pytest.mark.django_db
def test_structure_comment_access_hides_a_private_comment_from_a_visitor():
    dataset = DatasetFactory()
    version = VersionFactory(dataset=dataset, draft=True, status=VersionStatus.DRAFT)
    model = ModelFactory(dataset=dataset, metadata_version=version)
    private = _structure_comment_of(model, version, "private", COMMENT_UUID)
    public = _structure_comment_of(model, version, "public", "5c1e0a8e-4444-4a6b-8f7a-000000000002")

    result = comment_tags.comments({"request": None}, model, AnonymousUser(), True)

    assert [comment for comment, _form, _child in result["comments"]] == [public]
    assert private not in [comment for comment, _form, _child in result["comments"]]


@pytest.mark.parametrize(
    "model, verbose_name",
    [
        (Dataset, "Duomenų rinkinys"),
        (Request, "Prašymas"),
        (Project, "Panaudojimo atvejis"),
        (Organization, "Organizacija"),
        (DatasetStructure, "Struktūra"),
        (DatasetDistribution, "Pateiktis"),
    ],
)
def test_comment_target_model_has_lithuanian_verbose_name(model, verbose_name):
    assert "verbose_name" in model._meta.original_attrs
    assert model._meta.verbose_name == verbose_name


@pytest.mark.django_db
@pytest.mark.parametrize(
    "make, expected",
    [
        pytest.param(
            lambda: DatasetFactory(title={"lt": "Rinkinio pavadinimas", "en": "Dataset title"}),
            "Rinkinio pavadinimas",
            id="dataset",
        ),
        pytest.param(
            lambda: RequestFactory(translations__title_lt="Prašymo pavadinimas"), "Prašymo pavadinimas", id="request"
        ),
        pytest.param(lambda: ProjectFactory(title="Atvejo pavadinimas"), "Atvejo pavadinimas", id="project"),
        pytest.param(
            lambda: OrganizationFactory(title="Organizacijos pavadinimas"),
            "Organizacijos pavadinimas",
            id="organization",
        ),
        pytest.param(
            lambda: DatasetStructureFactory(dataset=DatasetFactory(title={"lt": "Rinkinys", "en": "Dataset"})),
            "Rinkinys",
            id="structure",
        ),
        pytest.param(
            lambda: DatasetDistributionFactory(title={"lt": "Pateikties pavadinimas", "en": "Distribution"}),
            "Pateikties pavadinimas",
            id="distribution",
        ),
    ],
)
def test_comment_target_str_is_its_title(make, expected):
    obj = make()
    fresh = type(obj).objects.get(pk=obj.pk)
    with translation.override("lt"):
        assert str(fresh) == expected
