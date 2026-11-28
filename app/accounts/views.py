from django.contrib.auth import login as start_session
from django.contrib.auth import logout as end_session
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from accounts.forms import LoginForm, SignupForm


@never_cache
@sensitive_post_parameters('password')
@require_http_methods(['GET', 'POST'])
def signup(request):
    if request.user.is_authenticated:
        return redirect('/')
    form = SignupForm(request.POST if request.method == 'POST' else None, label_suffix='')
    if request.method == 'POST' and form.is_valid() and form.register():
        return redirect('accounts:login')
    return render(request, 'accounts/signup.html', {'form': form})


def _local_return(request):
    target = request.POST.get('next') if request.method == 'POST' else request.GET.get('next')
    if target and target.startswith('/') and url_has_allowed_host_and_scheme(target, None):
        return target
    return '/'


@never_cache
@sensitive_post_parameters('password')
@require_http_methods(['GET', 'POST'])
def login(request):
    destination = _local_return(request)
    if request.user.is_authenticated:
        return redirect(destination)
    form = LoginForm(request, request.POST if request.method == 'POST' else None, label_suffix='')
    if request.method == 'POST' and form.is_valid():
        start_session(request, form.user)
        return redirect(destination)
    return render(request, 'accounts/login.html', {'form': form, 'next': destination})


@never_cache
@require_POST
def logout(request):
    if not request.user.is_authenticated:
        raise PermissionDenied
    end_session(request)
    return redirect('/')
