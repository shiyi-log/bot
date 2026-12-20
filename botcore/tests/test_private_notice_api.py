"""验证后台能区分秘书模式和 Bark 的独立网络开关。"""

import os
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase


class PrivateNoticeOverviewApiTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("notice-overview-admin"))

    @patch.dict(os.environ, {"ENABLE_PRIVATE_NOTICE_NETWORK": "0", "ENABLE_BARK_NETWORK": "1"}, clear=False)
    def test_bark_network_status_is_independent_from_private_notice_network(self):
        response = self.client.get("/api/private-notices/overview/")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["network_enabled"])
        self.assertFalse(response.json()["bark_network_enabled"])
        self.assertTrue(response.json()["bark_worker_enabled"])

    @patch.dict(os.environ, {"ENABLE_PRIVATE_NOTICE_NETWORK": "1", "ENABLE_BARK_NETWORK": "0"}, clear=False)
    def test_private_notice_network_can_run_without_bark(self):
        response = self.client.get("/api/private-notices/overview/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["network_enabled"])
        self.assertFalse(response.json()["bark_network_enabled"])
        self.assertFalse(response.json()["bark_worker_enabled"])
