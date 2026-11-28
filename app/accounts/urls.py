from django.urls import path

from accounts import views

app_name = 'accounts'

urlpatterns = [
    path('cadastro/', views.signup, name='signup'),
    path('entrar/', views.login, name='login'),
    path('sair/', views.logout, name='logout'),
]
