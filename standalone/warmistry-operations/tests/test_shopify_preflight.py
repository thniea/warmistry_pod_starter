from unittest.mock import patch
from app.preflight import collect_shopify_preflight

class FakeShopify:
    def __init__(self):
        self.calls=[]
    def graph(self, q):
        self.calls.append(q)
        if 'shop {' in q:
            return {'shop':{'myshopifyDomain':'warmistry-test.myshopify.com'}}
        if 'customers(' in q:
            return {'customers':{'nodes':[{'id':'gid://shopify/Customer/1'}]}}
        if 'products(' in q:
            return {'products':{'nodes':[]}}
        raise AssertionError('Unexpected query')
    def list_order_ids(self):
        self.calls.append('list_order_ids')
        return ['gid://shopify/Order/999'], None
    def order(self, gid):
        self.calls.append('order')
        return {'lineItems':{'nodes':[{'customAttributes':[{'key':'_tib_design_link_1','value':'https://example.com/print.png'}]}]},
                'shippingAddress':{'address1':'SENSITIVE-ADDRESS','city':'SENSITIVE-CITY'},
                'customer':{'id':'1','displayName':'SENSITIVE-NAME'},
                'customAttributes':[]}

def test_shopify_preflight_is_read_only_and_redacted():
    from app import preflight
    fake = FakeShopify()
    from dataclasses import replace
    with patch.object(preflight, 'settings', replace(preflight.settings, shopify_client_id='test-id', shopify_client_secret='test-secret')):
        data = collect_shopify_preflight(fake)
    assert data['authenticated'] and data['orders_read'] and data['order_detail_read']
    assert data['customers_read'] and data['products_read']
    assert data['sample_teeinblue_design_links'] == 1
    assert 'SENSITIVE' not in str(data)
    assert not any('mutation' in x.lower() for x in fake.calls)

def test_legacy_admin_api_token_no_oauth_exchange():
    from dataclasses import replace
    from app import shopify as module
    from unittest.mock import patch
    class NoNetwork:
        def post(self, *args, **kwargs):
            raise AssertionError("Legacy token must not contact the OAuth endpoint")
    mock_settings = replace(module.settings, shop_domain="warmistry-test.myshopify.com",
                            shopify_client_id="", shopify_client_secret="",
                            shopify_admin_api_access_token="legacy-opaque-secret")
    with patch.object(module, "settings", mock_settings):
        client = module.Shopify(client=NoNetwork())
        assert client.token() == "legacy-opaque-secret"
        assert client.token() == "legacy-opaque-secret"

def test_legacy_admin_token_configuration_in_probe():
    from dataclasses import replace
    from app import preflight
    mock_settings = replace(preflight.settings, shop_domain="warmistry-test.myshopify.com",
                            shopify_client_id="", shopify_client_secret="",
                            shopify_admin_api_access_token="legacy-opaque-secret")
    with patch.object(preflight, "settings", mock_settings):
        data = collect_shopify_preflight(FakeShopify())
    assert data["configured"] and data["authenticated"] and data["orders_read"]
    assert "legacy-opaque-secret" not in str(data)
