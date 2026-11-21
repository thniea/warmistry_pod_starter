"""Dashboard refresh is staff-only, bounded, read-only externally."""
from datetime import timedelta
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from shopify_staging.models import ShopifyOrderStaging, ShopifyFulfillmentSnapshot
from shopify_staging.snapshot_service import read_and_save_snapshot
from shopify_staging.fulfillment_api import ShopifyFulfillmentReadError
from routing.dashboard_sync import refresh_pending, sync_latest
from routing.models import ProviderDispatchAttempt

def info(name, status="FULFILLED"):
    return {"name":name,"financial_status":"PAID","fulfillment_status":status,
        "fulfillment_count":int(status=="FULFILLED"),"tracking_count":int(status=="FULFILLED"),
        "fulfillment_statuses":[],"fulfillment_order_access":"UNAVAILABLE","fulfillment_orders":[]}

class DashboardRefreshTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff=get_user_model().objects.create_user("refresh-staff",password="test",is_staff=True)
        cls.guest=get_user_model().objects.create_user("refresh-guest",password="test")
        cls.order=ShopifyOrderStaging.objects.create(shopify_order_gid="gid://shopify/Order/100",
            order_name="#TEST100",financial_status="PAID",fulfillment_status="UNFULFILLED")

    @patch("shopify_staging.snapshot_service.get_fulfillment_snapshot")
    def test_single_updates_fulfilled_and_preserves_positive_evidence(self, get):
        get.return_value=info(self.order.order_name)
        self.client.force_login(self.staff)
        url=reverse("routing:dashboard_refresh")
        res=self.client.post(url,{"action":"single","order_id":self.order.pk},follow=True)
        self.assertContains(res,"#TEST100: FULFILLED")
        self.order.refresh_from_db()
        self.assertEqual(self.order.fulfillment_status,"FULFILLED")
        self.assertEqual(self.order.fulfillment_snapshot.tracking_count,1)
        get.return_value=info(self.order.order_name,"UNFULFILLED")
        with self.assertRaises(ShopifyFulfillmentReadError):
            read_and_save_snapshot(self.order)
        self.order.refresh_from_db()
        self.assertEqual(self.order.fulfillment_status,"FULFILLED")
        self.assertFalse(ProviderDispatchAttempt.objects.exists())

    @patch("shopify_staging.snapshot_service.get_fulfillment_snapshot")
    def test_status_refresh_preserves_order_sync_time_and_queue_order(self, get):
        old_sync = timezone.now() - timedelta(days=2)
        ShopifyOrderStaging.objects.filter(pk=self.order.pk).update(last_synced_at=old_sync)
        self.order.refresh_from_db()
        newer = ShopifyOrderStaging.objects.create(
            shopify_order_gid="gid://shopify/Order/999",
            order_name="#TEST999", financial_status="PAID",
            fulfillment_status="UNFULFILLED",
        )
        get.return_value = info(self.order.order_name)
        read_and_save_snapshot(self.order)
        self.order.refresh_from_db()
        self.assertEqual(self.order.last_synced_at, old_sync)
        self.assertEqual(self.order.fulfillment_status, "FULFILLED")
        self.assertGreater(self.order.fulfillment_snapshot.checked_at, old_sync)
        newest = ShopifyOrderStaging.objects.order_by("-last_synced_at", "-pk").first()
        self.assertEqual(newest.pk, newer.pk)

    @patch("shopify_staging.snapshot_service.get_fulfillment_snapshot")
    def test_wrong_name_never_saved(self,get):
        get.return_value=info("#OTHER")
        with self.assertRaises(ShopifyFulfillmentReadError):
            read_and_save_snapshot(self.order)
        self.assertFalse(ShopifyFulfillmentSnapshot.objects.exists())

    @patch("routing.dashboard_sync.read_and_save_snapshot")
    def test_batch_max_five_excludes_completed_and_stops_on_error(self,read):
        for i in range(101,108):
            ShopifyOrderStaging.objects.create(shopify_order_gid=f"gid://shopify/Order/{i}",order_name=f"#TEST{i}",
                financial_status="PAID",fulfillment_status="FULFILLED" if i==107 else "UNFULFILLED")
        read.side_effect=lambda order: info(order.order_name)
        rows=refresh_pending()
        self.assertEqual(len(rows),5)
        self.assertNotIn("#TEST107",[r["name"] for r in rows])
        read.reset_mock()
        read.side_effect=ShopifyFulfillmentReadError("API unavailable")
        self.assertEqual(len(refresh_pending()),1)
        read.assert_called_once()

    @patch("routing.dashboard_sync.call_command")
    def test_sync_safe_options(self,call):
        sync_latest()
        self.assertEqual(call.call_args.args[0],"sync_shopify_recent")
        self.assertTrue(call.call_args.kwargs["preserve_history"])
        self.assertTrue(call.call_args.kwargs["save"])
        self.assertEqual(call.call_args.kwargs["limit"],100)

    @patch("routing.views.read_and_save_snapshot")
    def test_access_and_csrf(self,read):
        url=reverse("routing:dashboard_refresh")
        self.assertEqual(self.client.post(url,{"action":"single","order_id":self.order.pk}).status_code,302)
        self.client.force_login(self.guest)
        self.assertEqual(self.client.post(url,{"action":"single","order_id":self.order.pk}).status_code,302)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code,405)
        self.assertEqual(self.client.get(reverse("routing:dashboard")).status_code,200)
        strict=Client(enforce_csrf_checks=True)
        strict.force_login(self.staff)
        self.assertEqual(strict.post(url,{"action":"single","order_id":self.order.pk}).status_code,403)
        read.assert_not_called()


    @patch("shopify_staging.fulfillment_api.requests.post")
    def test_granted_scopes_read_only_and_write_implies_read(self,post):
        from unittest.mock import Mock
        from shopify_staging.fulfillment_api import check_granted_fulfillment_scopes
        post.side_effect=[
            Mock(status_code=200,json=lambda:{"access_token":"fake"}),
            Mock(status_code=200,json=lambda:{"data":{"currentAppInstallation":{"accessScopes":[
                {"handle":"read_orders"},{"handle":"write_merchant_managed_fulfillment_orders"}]}}}),
        ]
        with patch.dict("os.environ",{"SHOPIFY_SHOP":"demo.myshopify.com","SHOPIFY_CLIENT_ID":"fake",
                "SHOPIFY_CLIENT_SECRET":"fake","SHOPIFY_API_VERSION":"2026-10"}):
            scopes=check_granted_fulfillment_scopes()
        self.assertTrue(scopes["read_orders"])
        self.assertTrue(scopes["read_merchant_managed_fulfillment_orders"])
        self.assertFalse(scopes["read_third_party_fulfillment_orders"])
        self.assertFalse(scopes["read_assigned_fulfillment_orders"])
        self.assertIn("currentAppInstallation",post.call_args.kwargs["json"]["query"])
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
