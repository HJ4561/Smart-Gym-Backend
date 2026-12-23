from django.urls import path
from . import clock, views

app_name = 'staff'

urlpatterns = [
    path('', views.staff_list, name='list'),
    path('stats/', views.staff_stats, name='stats'),
    path('clock/', clock.clock, name='clock'),
    path('clock/location/', clock.clock_location, name='clock-location'),
    path('<int:staff_id>/', views.staff_detail, name='detail'),
]