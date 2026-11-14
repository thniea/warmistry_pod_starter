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
