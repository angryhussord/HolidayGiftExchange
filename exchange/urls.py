from django.urls import path

from . import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("lists/", views.lists, name="lists"),
    path("lists/<int:pk>/delete/", views.delete_list, name="delete_list"),
    path("family/", views.family, name="family"),
    path("family/<int:pk>/invite/", views.invite, name="invite"),
    path("join/<str:token>/", views.join, name="join"),
    path("rules/", views.rules, name="rules"),
    path("rules/<str:kind>/<int:pk>/delete/", views.delete_rule, name="delete_rule"),
    path("years/new/", views.create_year, name="create_year"),
    path("years/<int:pk>/", views.year_detail, name="year"),
    path("years/<int:pk>/participation/<int:member_pk>/", views.participation, name="participation"),
    path("years/<int:pk>/<str:action>/", views.year_action, name="year_action"),
    path("history/", views.history, name="history"),
]
