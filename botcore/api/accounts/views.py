from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from botcore.api.accounts.serializers import (
    TelegramLoginAccountSerializer,
    TelegramLoginCodeInput,
    TelegramLoginPasswordInput,
    TelegramLoginStartInput,
)
from botcore.models import TelegramLoginAccount
from botcore.services import telegram_account_login
from botcore.services.telegram_accounts import TelegramAccountError, login_runtime_status


class TelegramLoginAccountViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    backoffice_permissions = "accounts.manage"
    queryset = TelegramLoginAccount.objects.all()
    serializer_class = TelegramLoginAccountSerializer
    search_fields = [
        "phone",
        "telegram_id",
        "username",
        "first_name",
        "last_name",
        "label",
    ]

    @action(detail=False, methods=["post"], url_path="login/start")
    def login_start(self, request):
        try:
            data = TelegramLoginStartInput(data=request.data)
            data.is_valid(raise_exception=True)
            step = telegram_account_login.start_login(**data.validated_data)
        except TelegramAccountError as exc:
            return self._error_response(exc)
        return self._step_response(step)

    @action(detail=False, methods=["get"], url_path="runtime-status")
    @method_decorator(never_cache)
    def runtime_status(self, request):
        return Response(login_runtime_status())

    @action(detail=False, methods=["post"], url_path="login/code")
    def login_code(self, request):
        data = TelegramLoginCodeInput(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            step = telegram_account_login.submit_code(**data.validated_data)
        except TelegramAccountError as exc:
            return self._error_response(exc)
        return self._step_response(step)

    @action(detail=False, methods=["post"], url_path="login/password")
    def login_password(self, request):
        data = TelegramLoginPasswordInput(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            step = telegram_account_login.submit_password(**data.validated_data)
        except TelegramAccountError as exc:
            return self._error_response(exc)
        return self._step_response(step)

    @action(detail=True, methods=["post"], url_path="check")
    def check(self, request, *args, **kwargs):
        try:
            account = telegram_account_login.check_account(self.get_object())
        except TelegramAccountError as exc:
            return self._error_response(exc)
        return Response(self.get_serializer(account).data)

    def _step_response(self, step):
        return Response({
            "account": self.get_serializer(step.account).data,
            "account_id": step.account.pk,
            "next_step": step.next_step,
        })

    @staticmethod
    def _error_response(exc):
        status_code = status.HTTP_400_BAD_REQUEST
        if exc.code in {"network_disabled", "credentials_missing", "invalid_api_id"}:
            status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        elif exc.code == "flood_wait":
            status_code = status.HTTP_429_TOO_MANY_REQUESTS
        elif exc.code in {"timeout", "network_error", "telegram_error", "invalid_login_result"}:
            status_code = status.HTTP_502_BAD_GATEWAY
        elif exc.code in {"attempt_conflict", "database_busy"}:
            status_code = status.HTTP_409_CONFLICT
        response = {"detail": telegram_account_login.safe_error_message(exc.message)}
        if exc.retry_after is not None:
            response["retry_after"] = exc.retry_after
        return Response(response, status=status_code)
