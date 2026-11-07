from django.contrib import admin
from django.http import JsonResponse
from django.urls import path, include


def home(request):
    return JsonResponse({'project': 'Warmistry POD Manager', 'status': 'skeleton_ready', 'admin_url': '/admin/'})

urlpatterns = [
    path('', home, name='home'),
    path('admin/', admin.site.urls),
    path('routing/', include('routing.urls')),

]
admin.site.site_header = 'Warmistry POD – Quản trị nội bộ'
admin.site.site_title = 'Warmistry POD'
admin.site.index_title = 'Quản lý đơn hàng và xưởng'
