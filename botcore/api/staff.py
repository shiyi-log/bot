"""后台员工账号和角色管理。"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from django.db.models.functions import Trim
from rest_framework import serializers, viewsets
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response

from botcore.api.operator_access import BACKOFFICE_ROLE_PERMISSIONS, has_superuser_session
from botcore.api.pagination import StandardPagination


ROLE_NAMES = tuple(BACKOFFICE_ROLE_PERMISSIONS)


class StaffSerializer(serializers.ModelSerializer):
    roles = serializers.ListField(
        child=serializers.ChoiceField(choices=ROLE_NAMES), required=False,
    )
    password = serializers.CharField(write_only=True, required=False, min_length=10)
    name = serializers.CharField(source="first_name", required=False, allow_blank=True, max_length=150)

    class Meta:
        model = get_user_model()
        fields = (
            "id", "username", "name", "email", "is_active", "is_superuser",
            "roles", "password", "date_joined", "last_login",
        )
        read_only_fields = ("id", "date_joined", "last_login", "is_superuser")
        extra_kwargs = {"username": {"max_length": 150}}

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["roles"] = list(
            instance.groups.filter(name__in=ROLE_NAMES).order_by("name").values_list("name", flat=True),
        )
        return data

    def validate_username(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("用户名不能为空。")
        return value

    def validate_roles(self, value):
        return list(dict.fromkeys(value))

    def validate(self, attrs):
        if self.instance is None and not attrs.get("password"):
            raise serializers.ValidationError({"password": "新员工必须设置初始密码。"})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        roles = validated_data.pop("roles", [])
        password = validated_data.pop("password", None)
        if not password:
            raise serializers.ValidationError({"password": "新增员工必须设置密码。"})
        user_model = get_user_model()
        user = user_model.objects.create_user(password=password, is_staff=True, **validated_data)
        self._save_roles(user, roles)
        return user

    @transaction.atomic
    def update(self, instance, validated_data):
        request = self.context.get("request")
        if request is not None and request.user.pk == instance.pk and validated_data.get("is_active") is False:
            raise serializers.ValidationError({"is_active": "不能停用当前登录账号。"})
        if instance.is_superuser and validated_data.get("is_active") is False:
            active_admins = get_user_model().objects.filter(is_superuser=True, is_active=True).exclude(pk=instance.pk).exists()
            if not active_admins:
                raise serializers.ValidationError({"is_active": "不能停用最后一个超级管理员。"})
        roles = validated_data.pop("roles", serializers.empty)
        password = validated_data.pop("password", serializers.empty)
        for field, value in validated_data.items():
            setattr(instance, field, value)
        if password is not serializers.empty:
            instance.set_password(password)
        instance.is_staff = True
        instance.save()
        if roles is not serializers.empty:
            self._save_roles(instance, roles)
        return instance

    @staticmethod
    def _save_roles(user, roles):
        groups = []
        for name in roles:
            group, _ = Group.objects.get_or_create(name=name)
            groups.append(group)
        user.groups.set(groups)


class StaffViewSet(viewsets.ModelViewSet):
    """仅管理具名后台员工，删除操作执行可审计的停用。"""

    backoffice_permissions = {
        "list": "staff.manage", "retrieve": "staff.manage", "create": "staff.manage",
        "update": "staff.manage", "partial_update": "staff.manage", "destroy": "staff.manage",
    }
    serializer_class = StaffSerializer
    pagination_class = StandardPagination
    search_fields = ("username", "first_name", "email")
    lookup_value_regex = r"[1-9][0-9]*"

    def get_queryset(self):
        return get_user_model().objects.filter(is_staff=True).prefetch_related("groups").order_by("username")

    def get_paginated_response(self, data):
        response = super().get_paginated_response(data)
        # 首次创建提示取决于全体员工，不能随搜索结果或当前页改变。
        response.data["has_active_superuser"] = (
            self.get_queryset().filter(is_active=True, is_superuser=True)
            .alias(login_name=Trim("username")).exclude(login_name="").exists()
        )
        return response

    def check_object_permissions(self, request, obj):
        super().check_object_permissions(request, obj)
        if obj.is_superuser and request.method not in SAFE_METHODS and not has_superuser_session(request._request):
            raise PermissionDenied("请登录员工超级管理员账号后再修改或停用超级管理员。")

    def destroy(self, request, *args, **kwargs):
        user = self.get_object()
        if user.pk == request.user.pk:
            return Response({"detail": "不能停用当前登录账号。"}, status=400)
        if user.is_superuser and self.get_queryset().filter(is_active=True, is_superuser=True).count() <= 1:
            return Response({"detail": "不能停用最后一个超级管理员。"}, status=400)
        user.is_active = False
        user.save(update_fields=["is_active"])
        return Response(status=204)
