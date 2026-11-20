"""All supplier interactions mocked. No real writes during the test suite."""
from copy import deepcopy
from unittest.mock import patch, Mock
import requests
from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta
from pod.models import Workshop
from shopify_staging.models import ShopifyOrderStaging, ShopifyLineStaging, ShopifyFulfillmentSnapshot
from .models import ProviderProductMapping, ProviderManualVerification, PrintifyPilotSubmission
from .staging_routing import record_teeinblue_assigned_provider, save_staging_routing_draft, StagingRoutingError
from .manual_review import record_verification
from .pilot_control import request_pilot_review, review_pilot_offline, reserve_pilot_offline, revoke_pilot, PilotGateError
from .provider_api import ProviderProbeError
from .printify_pilot_production import prepare_pilot, approve_pilot, create_pilot_order, reconcile_pilot, send_pilot_to_production
from .shopify_pilot_source import normalize_pilot_order

ADDRESS = {"first_name":"Demo","last_name":"Customer","address1":"1 Test Road",
           "address2":"","city":"Test City","region":"CA","zip":"90001","country":"US",
           "email":"example@example.test","phone":"5550100000"}
CATALOG = {"blueprint_id":2769,"provider_id":39,"variant_id":407765,
           "area":{"position":"front","width_px":840,"height_px":801},
           "areas":[{"position":"front","width_px":840,"height_px":801}]}
FILE = {"width_px":945,"height_px":886,"sha256":"a"*64}

class ProductionPilotTests(TestCase):
    def setUp(self):
        self.staff=get_user_model().objects.create_user(username="staff",password="demo",is_staff=True)
        self.owner=get_user_model().objects.create_superuser(username="owner",email="owner@example.test",password="demo")
        provider=Workshop.objects.create(code="PRINTIFY",name="Printify")
        self.mapping=ProviderProductMapping.objects.create(source_sku="16301",source_variant="Heart Glass",provider=provider,
            catalog_item_id="2769",variant_id="407765",print_provider_id="39",print_area_key="front",is_active=True,is_verified=True)
        self.order=ShopifyOrderStaging.objects.create(shopify_order_gid="gid://shopify/Order/3301",order_name="#TEST3301",
            financial_status="PAID",fulfillment_status="UNFULFILLED")
        self.line=ShopifyLineStaging.objects.create(order=self.order,shopify_line_gid="gid://shopify/LineItem/3301",
            product_title="Test",quantity=1,fulfilled_sku="16301",variant_title="Heart Glass",customization_id="CUST-TEST",
            design_url="https://example.test/PRIVATE.png")
        record_teeinblue_assigned_provider(line_id=self.line.pk,provider_code="PRINTIFY",source_reference="PRODUCT-BASE-16301",actor=self.staff,confirmed=True)
        save_staging_routing_draft(line_id=self.line.pk,mode="ORIGINAL",selected_provider="",reason="",actor=self.staff,confirmed=True)
        ShopifyFulfillmentSnapshot.objects.create(order=self.order,financial_status="PAID",fulfillment_status="UNFULFILLED",
            fulfillment_count=0,tracking_count=0,fulfillment_order_access="ACCESSIBLE_PARTIAL_SCOPE")
        record_verification(line=self.line,original_provider="PRINTIFY",requested_provider="PRINTIFY",
            source_state=ProviderManualVerification.NOT_SENT,evidence_reference="Checked source manually, not sent",
            reviewer=self.staff,explicit_confirmation=True)
        self.intent=request_pilot_review(line_id=self.line.pk,actor=self.staff,rationale="Kiểm thử pilot an toàn",confirmed=True)
        review_pilot_offline(intent_id=self.intent.pk,actor=self.owner,confirmed=True)
        reserve_pilot_offline(intent_id=self.intent.pk,actor=self.owner,confirmed=True)
        self.kw={"intent_id":self.intent.pk,"actor":self.owner}
        self.confirm={**self.kw,"typed_reference":self.intent.reference,"confirmed":True}
        p="routing.printify_pilot_production."
        self.patchers=[
            patch.dict("os.environ",{"PRINTIFY_PILOT_LIVE_ENABLED":"NO","PRINTIFY_PILOT_SHOP_ID":"123",
                "PRINTIFY_PILOT_CURRENCY":"USD","PRINTIFY_API_TOKEN":"fake-test-only"}),
            patch(p+"_verify_teeinblue",return_value="source-fingerprint"),
            patch(p+"read_pilot_recipient",return_value=deepcopy(ADDRESS)),
            patch(p+"_printify_area",return_value=deepcopy(CATALOG)),
            patch(p+"inspect_stored_design",return_value=deepcopy(FILE)),
            patch(p+"_quote",return_value=500),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def prepare(self):
        obj=prepare_pilot(**self.kw)
        self.assertEqual(obj.shipping_minor,500)
        self.assertEqual(obj.state,obj.PREPARED)
        return approve_pilot(**self.kw,max_cost_minor=2000,confirmed=True)

    def raw(self,status="on-hold",cost=800):
        return {"id":"printify-123","metadata":{"shop_order_id":self.intent.reference},"status":status,
            "line_items":[{"external_id":self.intent.reference+"-L1","quantity":1,"variant_id":407765,
                "print_provider_id":39,"status":status,"cost":cost}],
            "shipments":[],"total_shipping":500,"total_tax":100,"shipping_method":1,"address_to":deepcopy(ADDRESS)}

    def test_default_off_and_private_fields_not_saved(self):
        r=self.prepare()
        self.assertEqual(r.state,r.APPROVED)
        self.assertNotIn("PRIVATE",r.payload_digest)
        self.assertNotIn("example@",str(r.__dict__))
        with patch("requests.post") as post:
            with self.assertRaises(ProviderProbeError):
                create_pilot_order(**self.confirm)
            post.assert_not_called()

    @patch.dict("os.environ",{"PRINTIFY_PILOT_LIVE_ENABLED":"YES"})
    def test_create_readback_send_once(self):
        self.prepare()
        with patch("requests.post") as post:
            def create_response(*args,**kwargs):
                self.assertEqual(PrintifyPilotSubmission.objects.get(intent=self.intent).state,"CREATE_IN_FLIGHT")
                self.assertTrue(args[0].endswith("/orders.json"))
                self.assertEqual(kwargs["json"]["external_id"],self.intent.reference)
                return Mock(status_code=201,json=lambda:{"id":"printify-123"})
            post.side_effect=create_response
            obj=create_pilot_order(**self.confirm)
            self.assertEqual(obj.state,obj.CREATE_REPORTED)
            with self.assertRaises(ProviderProbeError):
                create_pilot_order(**self.confirm)
            post.assert_called_once()
        with patch("routing.printify_pilot_production._get_json",return_value=self.raw()):
            obj=reconcile_pilot(**self.kw)
            self.assertEqual(obj.state,obj.CREATED)
            self.assertEqual(obj.actual_total_minor,1400)
            with patch("requests.post") as post:
                def send_response(*args,**kwargs):
                    self.assertEqual(PrintifyPilotSubmission.objects.get(intent=self.intent).state,"SEND_IN_FLIGHT")
                    self.assertTrue(args[0].endswith("/send_to_production.json"))
                    return Mock(status_code=200)
                post.side_effect=send_response
                obj=send_pilot_to_production(**self.confirm)
                self.assertEqual(obj.state,obj.SEND_REPORTED)
                with self.assertRaises(ProviderProbeError):
                    send_pilot_to_production(**self.confirm)
                post.assert_called_once()
        with patch("routing.printify_pilot_production._get_json",return_value=self.raw("in-production")):
            self.assertEqual(reconcile_pilot(**self.kw).state,"PRODUCTION_CONFIRMED")
        shipped = self.raw("fulfilled")
        shipped["shipments"] = [{"carrier": "USPS", "number": "TEST-TRACK-01"}]
        from .models import PrintifyOrderObservation
        with patch("routing.printify_pilot_production._get_json", return_value=shipped):
            reconcile_pilot(**self.kw)
            reconcile_pilot(**self.kw)
        observation = PrintifyOrderObservation.objects.get(provider_order_id="printify-123")
        self.assertEqual(observation.tracking_count, 1)
        self.assertEqual(observation.shipments, shipped["shipments"])
        from .tracking_email import send_tracking_notifications
        contact = {"data": {"order": {
            "id": observation.order.shopify_order_gid, "email": "pilot@example.test",
        }}}
        with patch.dict("os.environ", {
            "WARMISTRY_TRACKING_EMAIL_ENABLED": "YES",
            "WARMISTRY_SMTP_HOST": "smtp.example.test",
            "WARMISTRY_SMTP_FROM": "shipping@example.test",
        }), patch("routing.tracking_email._session_credentials", return_value=("shop", "version", "token")), patch(
            "routing.tracking_email._graphql", return_value=contact,
        ), patch("routing.tracking_email.send_mail", return_value=1) as send:
            send_tracking_notifications()
            send_tracking_notifications()
        send.assert_called_once()
        self.assertEqual(observation.trackingnotification.state, "SENT")
        with self.assertRaises(PilotGateError):
            revoke_pilot(**self.kw)
        with self.assertRaises(StagingRoutingError):
            save_staging_routing_draft(line_id=self.line.pk,mode="ORIGINAL",selected_provider="",reason="",actor=self.staff,confirmed=True)

    @patch.dict("os.environ",{"PRINTIFY_PILOT_LIVE_ENABLED":"YES"})
    def test_timeout_never_retry_and_wrong_readback(self):
        self.prepare()
        with patch("requests.post",side_effect=requests.Timeout) as post:
            obj=create_pilot_order(**self.confirm)
            self.assertEqual(obj.state,obj.CREATE_UNKNOWN)
            with self.assertRaises(ProviderProbeError):
                create_pilot_order(**self.confirm)
            post.assert_called_once()
        raw=self.raw()
        raw["metadata"]["shop_order_id"]="wrong"
        with patch("routing.printify_pilot_production._get_json",return_value=raw):
            with self.assertRaises(ProviderProbeError):
                reconcile_pilot(**self.kw,provider_order_id="printify-123")
        self.assertEqual(PrintifyPilotSubmission.objects.get(intent=self.intent).state,"CREATE_UNKNOWN")

    @patch.dict("os.environ",{"PRINTIFY_PILOT_LIVE_ENABLED":"YES"})
    def test_cost_or_artwork_change_blocks_send(self):
        self.prepare()
        with patch("requests.post",return_value=Mock(status_code=201,json=lambda:{"id":"printify-123"})):
            create_pilot_order(**self.confirm)
        with patch("routing.printify_pilot_production._get_json",return_value=self.raw()):
            reconcile_pilot(**self.kw)
        with patch("requests.post") as post:
            with patch("routing.printify_pilot_production._get_json",return_value=self.raw(cost=4000)):
                with self.assertRaises(ProviderProbeError):
                    send_pilot_to_production(**self.confirm)
            with patch("routing.printify_pilot_production.inspect_stored_design",return_value={**FILE,"sha256":"b"*64}):
                with self.assertRaises(ProviderProbeError):
                    send_pilot_to_production(**self.confirm)
            post.assert_not_called()

    @patch.dict("os.environ",{"PRINTIFY_PILOT_LIVE_ENABLED":"YES"})
    def test_expired_and_fulfilled_block_create(self):
        obj=self.prepare()
        obj.prepared_at=timezone.now()-timedelta(minutes=30)
        obj.save(update_fields=["prepared_at"])
        with patch("requests.post") as post:
            with self.assertRaises(ProviderProbeError):
                create_pilot_order(**self.confirm)
            post.assert_not_called()
        self.order.fulfillment_status="FULFILLED"
        self.order.save(update_fields=["fulfillment_status"])
        with self.assertRaises(ProviderProbeError):
            prepare_pilot(**self.kw)

    def test_ui_owner_only_and_get_no_network(self):
        url=reverse("routing:printify_pilot",args=[self.order.pk,self.line.pk])
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code,403)
        self.client.force_login(self.owner)
        with patch("requests.post") as post,patch("requests.get") as get:
            self.assertEqual(self.client.get(url).status_code,200)
            self.client.post(url,{"action":"prepare"})
            self.assertFalse(PrintifyPilotSubmission.objects.exists())
            post.assert_not_called()
            get.assert_not_called()
        strict=Client(enforce_csrf_checks=True)
        strict.force_login(self.owner)
        self.assertEqual(strict.post(url,{"action":"prepare"}).status_code,403)

    def test_shopify_source_exact_line_and_fo(self):
        payload={"id":self.order.shopify_order_gid,"name":self.order.order_name,
            "displayFinancialStatus":"PAID","displayFulfillmentStatus":"UNFULFILLED","cancelledAt":None,
            "email":ADDRESS["email"],"phone":ADDRESS["phone"],"fulfillments":[],
            "shippingAddress":{"firstName":"Demo","lastName":"Customer","address1":"1 Test Road","address2":"",
                "city":"Test City","provinceCode":"CA","zip":"90001","countryCodeV2":"US","phone":ADDRESS["phone"]},
            "lineItems":{"pageInfo":{"hasNextPage":False},"nodes":[{"id":self.line.shopify_line_gid,
                "quantity":1,"currentQuantity":1,"customAttributes":[
                    {"key":"_customization_id","value":self.line.customization_id},
                    {"key":"_tib_fulfilled_sku","value":self.line.fulfilled_sku},
                    {"key":"_tib_design_link","value":self.line.design_url}]}]},
            "fulfillmentOrders":{"pageInfo":{"hasNextPage":False},"nodes":[{"id":"fo","status":"OPEN","requestStatus":"UNSUBMITTED"}]}}
        self.assertEqual(normalize_pilot_order(payload,self.line),ADDRESS)
        for broken in ({**payload,"fulfillments":[{"id":"already"}]},
                       {**payload,"fulfillmentOrders":{"pageInfo":{"hasNextPage":True},"nodes":[]}},
                       {**payload,"cancelledAt":"2026-11-14"}):
            with self.assertRaises(ProviderProbeError):
                normalize_pilot_order(broken,self.line)
        row = payload["lineItems"]["nodes"][0]
        self.line.quantity = row["quantity"] = row["currentQuantity"] = 3
        self.assertEqual(normalize_pilot_order(payload, self.line, allow_multiple_units=True), ADDRESS)
        with self.assertRaises(ProviderProbeError):
            normalize_pilot_order(payload, self.line)
        payload["lineItems"]["nodes"].append({"id": "gid://shopify/LineItem/9999", "quantity": 1})
        self.assertEqual(normalize_pilot_order(
            payload, self.line, allow_multiple_units=True, allow_other_lines=True,
        ), ADDRESS)
        with self.assertRaises(ProviderProbeError):
            normalize_pilot_order(payload, self.line, allow_multiple_units=True)
        payload["lineItems"]["nodes"].pop()
        row["currentQuantity"] = 2
        with self.assertRaises(ProviderProbeError):
            normalize_pilot_order(payload, self.line, allow_multiple_units=True)


class DreamshipDispatchTests(TestCase):
    def test_claim_and_link_tracking(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        from .dreamship_dispatch import send_dreamship

        module = "routing.dreamship_dispatch."
        order = ShopifyOrderStaging.objects.create(order_name="#DREAMSHIP-TEST", shopify_order_gid="gid://shopify/Order/42")
        intent = SimpleNamespace(pk=1, reference="DREAMSHIP-TEST", line=SimpleNamespace(
            order=order, order_id=order.pk, quantity=3, design_url="https://example.test/design.png",
        ))
        actor = SimpleNamespace(is_active=True, is_superuser=True)
        mapping = SimpleNamespace(variant_id="16029", print_area_key="front")
        dispatch = MagicMock()
        remote = {"id": 123, "reference_id": intent.reference, "test_order": False}
        from contextlib import ExitStack
        with ExitStack() as stack:
            stack.enter_context(patch.dict("os.environ", {"DREAMSHIP_PILOT_LIVE_ENABLED": "YES", "DREAMSHIP_API_KEY": "fake"}))
            stack.enter_context(patch(module + "PilotDispatchIntent.objects", **{
                "select_related.return_value.get.return_value": intent,
                "select_for_update.return_value.get.return_value": intent,
            }))
            second = SimpleNamespace(pk=2, line=SimpleNamespace(
                order=order, order_id=order.pk, quantity=2, design_url="https://example.test/second.png",
            ))
            stack.enter_context(patch(module + "_order_intents", return_value=[intent, second]))
            records = stack.enter_context(patch(module + "DreamshipDispatch.objects"))
            records.filter.return_value.exists.side_effect = [False, True]
            dispatch.pk = 11
            other_dispatch = MagicMock(pk=12)
            records.get_or_create.side_effect = [(dispatch, True), (other_dispatch, True)]
            records.get.return_value = SimpleNamespace(remote_id="123", state="ACCEPTED")
            stack.enter_context(patch(module + "_validate", return_value=mapping))
            stack.enter_context(patch(module + "_verify_teeinblue"))
            stack.enter_context(patch(module + "read_pilot_recipient", return_value=ADDRESS))
            stack.enter_context(patch(module + "inspect_stored_design"))
            stack.enter_context(patch(module + "inspect_dreamship_item", return_value={
                "variant_id_found": True, "mapping_area_found": True,
            }))
            post = stack.enter_context(patch(module + "requests.post", return_value=Mock(status_code=201, json=lambda: remote)))
            args = {"intent_id": 1, "actor": actor, "reference": intent.reference, "confirmed": True}
            self.assertEqual(send_dreamship(**args).remote_id, "123")
            records.filter.assert_any_call(pk__in=[11, 12])
            self.assertEqual(records.filter.return_value.update.call_args.kwargs["state"], "ACCEPTED")
            with self.assertRaises(ProviderProbeError):
                send_dreamship(**args)
            post.assert_called_once()
            self.assertEqual([item["quantity"] for item in post.call_args.kwargs["json"]["line_items"]], [3, 2])
        from .models import ExternalProviderTracking
        self.assertTrue(ExternalProviderTracking.objects.filter(order=order, provider="DREAMSHIP", remote_id="123").exists())


    def test_tracking_retains_separate_dreamship_fulfillments(self):
        from .provider_tracking import read_tracking

        order = ShopifyOrderStaging(shopify_order_gid="gid://shopify/Order/42")
        data = {"id": 123, "platform_id": "42", "test_order": False, "fulfillments": [
            {"id": 12, "trackings": [{"tracking_number": "SHIP-1", "carrier": "USPS"}]},
            {"id": 13, "trackings": [{"tracking_number": "SHIP-2", "carrier": "USPS"}]},
        ]}
        with patch.dict("os.environ", {"DREAMSHIP_API_KEY": "fake"}), patch(
            "routing.provider_tracking._get_json", return_value=data,
        ):
            self.assertEqual(read_tracking("DREAMSHIP", "123", order), [
                {"number": "SHIP-1", "carrier": "USPS", "fulfillment_id": "12"},
                {"number": "SHIP-2", "carrier": "USPS", "fulfillment_id": "13"},
            ])
