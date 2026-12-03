from django.urls import path

from vitrina.api_example.views import YamlFileImportView
from vitrina.structure.views import (
    DatasetStructureView,
    PublishVersionView,
    ModelScopeCreateView,
    ModelScopeUpdateView,
    ModelScopeDeleteView,
    ModelScopeDetailView,
)
from vitrina.structure.views import DatasetStructureExportView
from vitrina.structure.views import DatasetStructureExportOpenAPIView
from vitrina.structure.views import ModelStructureView
from vitrina.structure.views import PropertyStructureView
from vitrina.structure.views import ModelDataView
from vitrina.structure.views import ObjectDataView
from vitrina.structure.views import EnumCreateView
from vitrina.structure.views import EnumUpdateView
from vitrina.structure.views import EnumDeleteView
from vitrina.structure.views import EnumNamedUpdateView
from vitrina.structure.views import EnumNamedDeleteView
from vitrina.structure.views import GetAllApiView
from vitrina.structure.views import GetOneApiView
from vitrina.structure.views import ChangesApiView
from vitrina.structure.views import ModelCreateView
from vitrina.structure.views import ModelDeleteView
from vitrina.structure.views import ModelUpdateView
from vitrina.structure.views import PropertyCreateView
from vitrina.structure.views import PropertyUpdateView
from vitrina.structure.views import CreateBasePropertyView
from vitrina.structure.views import DeleteBasePropertyView
from vitrina.structure.views import ParamCreateView
from vitrina.structure.views import ParamUpdateView
from vitrina.structure.views import ParamDeleteView
from vitrina.structure.views import DatasetStructureHistoryView
from vitrina.structure.views import ModelHistoryView
from vitrina.structure.views import PropertyHistoryView
from vitrina.structure.views import get_updated_summary
from vitrina.structure.views import VersionListView
from vitrina.structure.views import VersionDetailView
from vitrina.structure.views import get_model_data_count
from vitrina.structure.views import get_model_data
from vitrina.structure.views import ModelDataTableView
from vitrina.structure.views import ObjectDataTableView
from vitrina.structure.views import get_object_data
from vitrina.structure.views import get_property_data
from vitrina.structure.views import PropertyGraphView
from vitrina.structure.views import DatasetStructureUMLView
from vitrina.structure.views import VersionManifestStateView, VersionManifestStatusView
from vitrina.structure.views import VersionManifestRetryView
from vitrina.structure.views import EndServiceSupportView

urlpatterns = [
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/",
        DatasetStructureView.as_view(),
        name="dataset-structure",
    ),
    path(
        "datasets/<int:pk>/models/",
        DatasetStructureView.as_view(),
        name="dataset-structure-no-version",
    ),
    path(
        "datasets/<int:pk>/models/history/",
        DatasetStructureHistoryView.as_view(),
        name="dataset-structure-history-no-version",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/history/",
        DatasetStructureHistoryView.as_view(),
        name="dataset-structure-history",
    ),
    path("datasets/<int:pk>/versions/<int:version_id>/models/add/", ModelCreateView.as_view(), name="model-create"),
    path("datasets/<int:pk>/models/add/", ModelCreateView.as_view(), name="model-create-no-version"),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/change/",
        ModelUpdateView.as_view(),
        name="model-update",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/delete/",
        ModelDeleteView.as_view(),
        name="model-delete",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/add/",
        PropertyCreateView.as_view(),
        name="property-create",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/",
        ModelStructureView.as_view(),
        name="model-structure",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/history/",
        ModelHistoryView.as_view(),
        name="model-history",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/<str:prop>/",
        PropertyStructureView.as_view(),
        name="property-structure",
    ),
    path(
        "datasets/<int:pk>/models/<str:model>/<str:prop>/data/",
        get_property_data,
        name="property-data",  # not used
    ),
    path(
        "datasets/<int:pk>/models/<str:model>/<str:prop>/graph/",
        PropertyGraphView.as_view(),
        name="property-graph",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/<str:prop>/history/",
        PropertyHistoryView.as_view(),
        name="property-history",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/<str:prop>/change/",
        PropertyUpdateView.as_view(),
        name="property-update",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/data/<str:model>/",
        ModelDataView.as_view(),
        name="model-data",
    ),
    path(
        "datasets/<int:pk>/data/<str:model>/",
        ModelDataView.as_view(),
        name="model-data-no-version",
    ),
    path(
        "datasets/<int:pk>/data/<str:model>/count/",
        get_model_data_count,
        name="model-data-count",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/data/<str:model>/table/",
        ModelDataTableView.as_view(),
        name="model-data-table",
    ),
    path(
        "datasets/<int:pk>/data/<str:model>/table-data/",
        get_model_data,
        name="model-data-table-data",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/data/<str:model>/<str:uuid>/",
        ObjectDataView.as_view(),
        name="object-data",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/data/<str:model>/<str:uuid>/table/",
        ObjectDataTableView.as_view(),
        name="object-data-table",
    ),
    path(
        "datasets/<int:pk>/data/<str:model>/<str:uuid>/table-data/",
        get_object_data,
        name="object-data-table-data",  # not used
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/resource/<str:resource>/params/add/",
        ParamCreateView.as_view(),
        name="param-create",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/resource/<str:resource>/params/<str:param>/change/",
        ParamUpdateView.as_view(),
        name="param-update",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/resource/<str:resource>/params/<str:param>/delete/",
        ParamDeleteView.as_view(),
        name="param-delete",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/<str:prop>/inherit/",
        CreateBasePropertyView.as_view(),
        name="base-property-create",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/<str:prop>/uninherit/",
        DeleteBasePropertyView.as_view(),
        name="base-property-delete",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/api/getall/<str:model>/",
        GetAllApiView.as_view(),
        name="getall-api",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/api/getone/<str:model>/<str:uuid>/",
        GetOneApiView.as_view(),
        name="getone-api",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/api/changes/<str:model>/",
        ChangesApiView.as_view(),
        name="changes-api",
    ),
    path(
        "datasets/<int:pk>/structure/export/",
        DatasetStructureExportView.as_view(),
        name="dataset-structure-export-no-version",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/structure/export/",
        DatasetStructureExportView.as_view(),
        name="dataset-structure-export",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/structure/export/openapi/",
        DatasetStructureExportOpenAPIView.as_view(),
        name="dataset-structure-export-openapi",
    ),
    path(
        "datasets/<int:pk>/structure/export/openapi/",
        DatasetStructureExportOpenAPIView.as_view(),
        name="dataset-structure-export-openapi-no-version",
    ),
    path("get_updated_summary/", get_updated_summary, name="get_updated_summary"),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/manifest/",
        VersionManifestStatusView.as_view(),
        name="version-manifest-status",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/manifest/state/",
        VersionManifestStateView.as_view(),
        name="version-manifest-state",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/manifest/retry/",
        VersionManifestRetryView.as_view(),
        name="version-manifest-retry",
    ),
    path(
        "datasets/<int:pk>/service/majors/<int:major>/end-support/",
        EndServiceSupportView.as_view(),
        name="service-end-support",
    ),
    path("datasets/<int:pk>/version/", VersionListView.as_view(), name="version-list"),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/add/",
        PublishVersionView.as_view(),
        name="version-create",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/",
        VersionDetailView.as_view(),
        name="version-detail",
    ),
    path("datasets/<int:pk>/examples/upload/", YamlFileImportView.as_view(), name="file_upload"),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/structure/uml/",
        DatasetStructureUMLView.as_view(),
        name="dataset-structure-uml-view",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/scope/add/",
        ModelScopeCreateView.as_view(),
        name="model-scope-create",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/scope/<str:scope>/change/",
        ModelScopeUpdateView.as_view(),
        name="model-scope-update",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/scope/<str:scope>/delete/",
        ModelScopeDeleteView.as_view(),
        name="model-scope-delete",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/scope/<str:scope>/",
        ModelScopeDetailView.as_view(),
        name="model-scope-detail",
    ),
    # After the scope routes: `<str:prop>/<str:enum_item>/change/` would take `scope/<scope>/change/`.
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/<str:prop>/enum/add/",
        EnumCreateView.as_view(),
        name="enum-create",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/<str:prop>/<str:enum_item>/change/",
        EnumUpdateView.as_view(),
        name="enum-update",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/models/<str:model>/<str:prop>/<str:enum_item>/delete/",
        EnumDeleteView.as_view(),
        name="enum-delete",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/enums/<str:enum>/change/",
        EnumNamedUpdateView.as_view(),
        name="enum-named-update",
    ),
    path(
        "datasets/<int:pk>/versions/<int:version_id>/enums/<str:enum>/delete/",
        EnumNamedDeleteView.as_view(),
        name="enum-named-delete",
    ),
]
