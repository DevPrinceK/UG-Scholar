from django.urls import path

from . import views

app_name = "dashboard"

# dashboard
urlpatterns = [
    path('', views.IndexView.as_view(), name='index'),
    path('search/', views.GlobalSearchView.as_view(), name='global_search'),
]

# administrators
urlpatterns += [
    path('administrators/', views.AdministratorsView.as_view(), name='administrators'),
    path('create-administrator/', views.CreateUpdateAdministratorView.as_view(), name='create_administrator'), #noqa
    path('manual-fetch/', views.ManualFetchView.as_view(), name='manual_fetch'),
    path(
        'manual-fetch/<int:run_id>/retry-failed/',
        views.RetryFailedSyncRunView.as_view(),
        name='retry_failed_fetch',
    ),
    path('manual-fetch/status/', views.ManualFetchStatusView.as_view(), name='manual_fetch_status'),
]

# author and publications
urlpatterns += [
    path('authors/', views.AuthorsView.as_view(), name='authors'),
    path('authors/<int:pk>/', views.AuthorDetailsView.as_view(), name='author_details'),
    path('authors/<int:pk>/edit/', views.EditAuthorView.as_view(), name='edit_author'),
    path('create-author/', views.CreateUpdateAuthorView.as_view(), name='create_author'),
    path('publications/', views.PublicationsView.as_view(), name='publications'),
    path('publications/refresh/', views.RefreshPublicationsView.as_view(), name='refresh_publications'),
    path('download-sample-file/', views.DownloadSampleBulkFileView.as_view(), name='download_aut_csv'), #noqa
    path('bulk-upload-authors/', views.BulkUploadAuthorView.as_view(), name='bulk_upload_authors'), #noqa
]

# breakdown
urlpatterns += [
    path('colleges/', views.CollegesView.as_view(), name='colleges'),
    path('college-details/', views.CollegeDetailsView.as_view(), name='college_details'),
    path('institutions-and-centers/', views.FacultiesView.as_view(), name='faculties'),
    path('institution-details/', views.FacultyDetailsView.as_view(), name='institution_details'),
    path('departments/', views.DepartmentsView.as_view(), name='departments'),
    path('department-details/', views.DepartmentDetailsView.as_view(), name='department_details'), #noqa
]

# profile
urlpatterns += [
    path('profile/', views.ProfileView.as_view(), name='profile'),
    path('change-profile-picture/', views.ChangeProfilePictureView.as_view(), name='change_pp'), #noqa
]

# logs
urlpatterns += [
    path('logs/', views.LogsView.as_view(), name='logs'),
]
