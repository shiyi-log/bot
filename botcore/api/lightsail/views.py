"""光帆管理接口始终要求已登录的员工超管会话。"""

from django.conf import settings
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables
from rest_framework.parsers import JSONParser
from rest_framework.renderers import JSONRenderer
from rest_framework.response import Response
from rest_framework.views import APIView

from botcore.api.lightsail import serializers
from botcore.lightsail import service
from botcore.lightsail.client import LightsailError, available_regions
from botcore.models import LightsailAccount


@sensitive_variables()
def _validated(serializer):
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


@method_decorator(never_cache, name="dispatch")
class LightsailView(APIView):
    backoffice_permissions = "lightsail.manage"
    parser_classes = [JSONParser]
    renderer_classes = [JSONRenderer]

    def check_permissions(self, request):
        super().check_permissions(request)
        service.check_module()

    def handle_exception(self, exc):
        if isinstance(exc, LightsailError):
            return Response({"detail": str(exc)}, status=exc.status)
        return super().handle_exception(exc)


class Accounts(LightsailView):
    def get(self, request):
        accounts = LightsailAccount.objects.order_by("id").defer("access_key_ciphertext", "secret_key_ciphertext")
        return Response({
            "accounts": serializers.AccountOutput(accounts, many=True).data,
            "regions": available_regions(),
            "network_enabled": settings.ENABLE_AWS_LIGHTSAIL_NETWORK,
        })

    def post(self, request):
        account = service.save_account(_validated(serializers.AccountInput(data=request.data)))
        return Response(serializers.AccountOutput(account).data, status=201)


class Account(LightsailView):
    def patch(self, request, account_id):
        account = service.save_account(
            _validated(serializers.AccountPatch(data=request.data, partial=True)), account_id,
        )
        return Response(serializers.AccountOutput(account).data)

    def delete(self, request, account_id):
        params = _validated(serializers.VersionInput(data=request.query_params))
        service.remove_account(account_id, **params)
        return Response(status=204)


class Catalog(LightsailView):
    def get(self, request, account_id):
        scope = _validated(serializers.Scope(data=request.query_params))
        return Response(service.client_for(account_id, **scope).catalog())


class Instances(LightsailView):
    def get(self, request, account_id):
        scope = _validated(serializers.Scope(data=request.query_params))
        return Response({"instances": service.client_for(account_id, **scope).instances()})

    def post(self, request, account_id):
        data = _validated(serializers.CreateInstance(data=request.data))
        return Response(service.submit(account_id, data), status=202)


class Actions(LightsailView):
    def post(self, request, account_id):
        data = _validated(serializers.InstanceAction(data=request.data))
        return Response(service.submit(account_id, data), status=202)
