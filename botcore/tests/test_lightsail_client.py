import os
from datetime import UTC, datetime, timedelta
from unittest import TestCase
from unittest.mock import Mock, patch

from botocore.exceptions import ReadTimeoutError
from botocore.stub import Stubber

from botcore.lightsail.client import LightsailClient, LightsailError, available_regions


REGION = "us-east-1"
NAME = "test-instance"
ZONE = "us-east-1a"
INSTANCE = {
    "name": NAME, "arn": "arn:aws:lightsail:us-east-1:synthetic:Instance/test",
    "createdAt": datetime(2026, 1, 1, tzinfo=UTC),
    "location": {"availabilityZone": ZONE, "regionName": REGION},
    "state": {"name": "running"}, "bundleId": "nano_3_0", "blueprintId": "os-test",
    "privateIpAddress": "10.0.0.1", "publicIpAddress": "192.0.2.1",
    "tags": [{"key": "internal", "value": "sensitive"}], "sshKeyName": "sensitive",
}
OPERATION = {"id": "op-1", "resourceName": NAME, "resourceType": "Instance", "status": "Started"}


class LightsailClientTests(TestCase):
    def setUp(self):
        self.transport = self.enterContext(patch(
            "botocore.httpsession.URLLib3Session.send", side_effect=AssertionError("测试禁止外部请求"),
        ))
        self.enterContext(patch.dict(os.environ, {
            "AWS_ENDPOINT_URL_LIGHTSAIL": "https://example.invalid",
            "AWS_PROFILE": "missing-test-profile",
            "AWS_EC2_METADATA_DISABLED": "true",
        }))
        self.before_read = Mock()
        self.client = LightsailClient("synthetic-access", "synthetic-secret", REGION, before_read=self.before_read)
        self.stub = Stubber(self.client._client)
        self.addCleanup(self.stub.assert_no_pending_responses)

    def test_regional_session_isolated_from_default_profile_and_endpoint(self):
        self.assertIn(REGION, available_regions())
        self.assertNotIn("cn-north-1", available_regions())
        meta = self.client._client.meta
        self.assertEqual(meta.endpoint_url, "https://lightsail.us-east-1.amazonaws.com")
        self.assertEqual(meta.config.retries["total_max_attempts"], 1)
        self.assertEqual((meta.config.connect_timeout, meta.config.read_timeout), (3, 8))
        for args in (("", "secret", REGION), ("access", "", REGION), ("key", "secret", "bad.example")):
            with self.subTest(args=args), self.assertRaises(LightsailError) as caught:
                LightsailClient(*args, before_read=self.before_read)
            self.assertEqual(caught.exception.status, 400)
        self.transport.assert_not_called()

    def test_instances_follow_pages_and_only_expose_list_fields(self):
        self.stub.add_response("get_instances", {"instances": [INSTANCE], "nextPageToken": "next"}, {})
        self.stub.add_response("get_instances", {
            "instances": [{**INSTANCE, "name": "second", "arn": "arn:test:second"}],
        }, {"pageToken": "next"})
        self.stub.add_response("get_instance", {"instance": INSTANCE}, {"instanceName": NAME})
        self.stub.add_response("get_instance", {
            "instance": {**INSTANCE, "createdAt": INSTANCE["createdAt"] + timedelta(hours=1)},
        }, {"instanceName": NAME})
        with self.stub:
            first, second = self.client.instances()
            self.assertEqual(first, self.client.instance(NAME))
            self.assertNotEqual(first["identity"], self.client.instance(NAME)["identity"])
        self.assertNotEqual(first["identity"], second["identity"])
        self.assertRegex(first.pop("identity"), r"^[0-9a-f]{64}$")
        self.assertEqual(first, {
            "name": NAME, "state": "running", "zone": ZONE, "blueprint_id": "os-test",
            "bundle_id": "nano_3_0", "public_ip": "192.0.2.1", "private_ip": "10.0.0.1",
            "created_at": "2026-01-01T00:00:00+00:00",
        })

    def test_network_close_stops_pagination_and_remaining_catalog_calls(self):
        closed = LightsailError("AWS 网络已关闭。", 503)
        self.before_read.side_effect = [None, closed, None, closed]
        self.stub.add_response("get_instances", {"instances": [INSTANCE], "nextPageToken": "next"})
        self.stub.add_response("get_regions", {"regions": []}, {"includeAvailabilityZones": True})
        with self.stub:
            for query in (self.client.instances, self.client.catalog):
                with self.subTest(query=query), self.assertRaises(LightsailError) as caught:
                    query()
                self.assertEqual(caught.exception.status, 503)
        self.transport.assert_not_called()

    def test_unusable_instance_identity_and_invalid_second_page_reject_the_whole_response(self):
        with self.stub:
            self.stub.add_response("get_instance", {"instance": {**INSTANCE, "name": "other"}})
            with self.assertRaises(LightsailError):
                self.client.instance(NAME)
            self.stub.add_response("get_instances", {"instances": [INSTANCE], "nextPageToken": "next"})
            self.stub.add_response("get_instances", {"instances": [{"name": NAME}]})
            with self.assertRaises(LightsailError):
                self.client.instances()
            self.stub.add_response("get_instances", {"instances": []})
            self.assertEqual(self.client.instances(), [])

    def test_catalog_selects_available_zones_and_active_dual_stack_bundles(self):
        blueprint = {
            "blueprintId": "os-test", "name": "Test", "version": "1", "minPower": 100,
            "platform": "LINUX_UNIX", "isActive": True,
        }
        bundle = {
            "bundleId": "nano_3_0", "price": 5.0, "ramSizeInGb": 0.5, "cpuCount": 2,
            "transferPerMonthInGb": 1000, "diskSizeInGb": 20, "power": 200,
            "publicIpv4AddressCount": 1, "supportedPlatforms": ["LINUX_UNIX"], "isActive": True,
        }
        self.stub.add_response("get_regions", {"regions": [
            {"name": REGION, "availabilityZones": [
                {"zoneName": ZONE, "state": "available"}, {"zoneName": "us-east-1b", "state": "unavailable"},
            ]},
            {"name": "us-east-2", "availabilityZones": [{"zoneName": "us-east-2a", "state": "available"}]},
        ]}, {"includeAvailabilityZones": True})
        self.stub.add_response("get_blueprints", {
            "blueprints": [{**blueprint, "isActive": False}, {**blueprint, "appCategory": "LfR"}],
            "nextPageToken": "more",
        }, {"includeInactive": False})
        self.stub.add_response("get_blueprints", {"blueprints": [blueprint]}, {
            "includeInactive": False, "pageToken": "more",
        })
        self.stub.add_response("get_bundles", {"bundles": [
            {**bundle, "publicIpv4AddressCount": 0}, {**bundle, "isActive": False},
            {**bundle, "supportedAppCategories": ["LfR"]}, {**bundle, "bundleId": "nano_high_cpu_3_0"},
        ], "nextPageToken": "next"}, {"includeInactive": False})
        self.stub.add_response("get_bundles", {"bundles": [bundle]}, {"includeInactive": False, "pageToken": "next"})
        with self.stub:
            self.assertEqual(self.client.catalog(), {
                "zones": [ZONE],
                "blueprints": [{
                    "id": "os-test", "name": "Test", "platform": "LINUX_UNIX", "version": "1", "min_power": 100,
                }],
                "bundles": [{
                    "id": "nano_3_0", "price": 5, "ram_gb": 0.5, "cpu": 2, "disk_gb": 20,
                    "transfer_gb": 1000, "platforms": ["LINUX_UNIX"], "power": 200,
                }],
            })

    def test_creates_a_single_instance_and_dispatches_only_allowed_actions(self):
        response = {"operations": [OPERATION]}
        expected = {"operation_id": "op-1", "status": "Started"}
        self.stub.add_response("create_instances", response, {
            "instanceNames": [NAME], "availabilityZone": ZONE, "blueprintId": "os-test",
            "bundleId": "nano_3_0", "ipAddressType": "dualstack",
        })
        with self.stub:
            self.assertEqual(self.client.create(NAME, ZONE, "os-test", "nano_3_0"), expected)
            for action in ("start", "stop", "reboot", "delete"):
                self.stub.add_response(f"{action}_instance", response, {"instanceName": NAME})
                self.assertEqual(self.client.act(action, NAME), expected)
            with self.assertRaises(LightsailError) as caught:
                self.client.act("delete_key_pair", NAME)
            self.assertEqual(caught.exception.status, 400)

    def test_failed_or_ambiguous_operations_cannot_be_reported_as_success(self):
        for operations in (
            [], [{**OPERATION, "status": "Failed", "errorDetails": "sensitive"}],
            [{**OPERATION, "resourceName": "different"}], [{**OPERATION, "status": "unexpected"}],
            [OPERATION, {**OPERATION, "errorCode": "sensitive"}],
        ):
            self.stub.add_response("start_instance", {"operations": operations})
            with self.subTest(operations=operations), self.stub, self.assertRaises(LightsailError) as caught:
                self.client.act("start", NAME)
            self.assertNotIn("sensitive", str(caught.exception))

    def test_aws_exceptions_are_sanitized(self):
        for code, status in (
            ("InvalidInputException", 400), ("NotFoundException", 409), ("ThrottlingException", 429),
            ("AccessDeniedException", 502), ("ServiceException", 502),
        ):
            self.stub.add_client_error("get_instance", code, service_message="sensitive")
            with self.subTest(code=code), self.stub, self.assertRaises(LightsailError) as caught:
                self.client.instance(NAME)
            self.assertEqual(caught.exception.status, status)
            self.assertNotIn("sensitive", str(caught.exception))

    def test_no_automatic_retry_on_uncertain_delete(self):
        self.transport.side_effect = ReadTimeoutError(endpoint_url="https://example.invalid/sensitive")
        with self.assertRaises(LightsailError) as caught:
            self.client.act("delete", NAME)
        self.assertEqual(caught.exception.status, 504)
        self.assertNotIn("sensitive", str(caught.exception))
        self.assertIn("先刷新", str(caught.exception))
        self.transport.assert_called_once()
        request = self.transport.call_args.args[0]
        self.assertIn(b"Credential=synthetic-access/", request.headers["Authorization"])
