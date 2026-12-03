"""Read-only Teeinblue MCP catalog API contract tests."""
from dataclasses import replace
from unittest.mock import patch
import httpx
import pytest
from app import teeinblue_mcp as m

class MockMCP:
    def __init__(self): self.calls=[]
    def post(self, url, headers, json):
        self.calls.append(json['method'])
        if json['method']=='notifications/initialized':
            return httpx.Response(202, request=httpx.Request('POST',url))
        if json['method']=='initialize':
            data={'protocolVersion':'2025-06-18','capabilities':{'tools':{}}}
        elif json['method']=='tools/list':
            data={'tools':[
                {'name':'list-products-tool','inputSchema':{'properties':{}}},
                {'name':'get-product-tool','inputSchema':{'required':['product_id'],'properties':{'product_id':{}}}},
                {'name':'list-product-variants-tool','inputSchema':{'required':['product_id'],'properties':{'product_id':{}}}},
                {'name':'list-printareas-tool','inputSchema':{'properties':{'product_id':{}}}},
                {'name':'delete-product-tool','inputSchema':{}}]}
        else:
            assert json['method']=='tools/call'
            tool=json['params']['name']
            if tool=='list-products-tool':
                data={'structuredContent':{'data':[{'id':789,'title':'secret-product-name'}]}}
            elif tool=='get-product-tool':
                assert json['params']['arguments']['product_id']==789
                data={'structuredContent':{'data':{'id':789,'fulfillment_provider':{'name':'private-vendor'},'catalog_id':'private-id'}}}
            elif tool=='list-product-variants-tool':
                assert json['params']['arguments']['product_id']==789
                data={'structuredContent':{'data':[{'sku':'private-sku','id':11}]}}
            else:
                assert tool=='list-printareas-tool'
                assert json['params']['arguments']['product_id']==789
                data={'structuredContent':{'data':[{'id':1,'width':400}]}}
        return httpx.Response(200,json={'jsonrpc':'2.0','id':json['id'],'result':data},
            request=httpx.Request('POST',url))

def test_only_catalog_read_tool_is_invoked():
    setting=replace(m.settings,teeinblue_mcp_token='test-token',
        teeinblue_mcp_url='https://api.teeinblue.com/mcp')
    fake=MockMCP()
    with patch.object(m,'settings',setting):
        result=m.verify_product_catalog(fake)
    assert result['status']=='tools_discovered'
    assert result['list_products']['status']=='called'
    assert 'delete-product-tool' not in result['tools']
    assert fake.calls==['initialize','notifications/initialized','tools/list',
        'tools/call','tools/call','tools/call','tools/call']
    assert result['get_product']['shape']['product_fields']==['catalog_id','fulfillment_provider','id']
    assert result['product_variants']['shape']['product_fields']==['id','sku']
    assert result['product_printareas']['status']=='called'
    assert 'private-vendor' not in str(result) and 'private-id' not in str(result)
    with patch.object(m,'settings',setting):
        with pytest.raises(m.TeeinblueMCPError):
            m.TeeinblueMCP(fake).call('delete-product-tool')

def test_requires_separate_mcp_access():
    setting=replace(m.settings,teeinblue_mcp_token='')
    with patch.object(m,'settings',setting):
        assert m.verify_product_catalog()['status']=='missing_mcp_access_token'


def test_specific_product_base_read_only_and_exact_mapping_checks():
    class MockCatalog:
        def __init__(self, client=None):self.calls=[]
        def initialize(self):self.calls.append('initialize')
        def discovery(self):
            return {key:{} for key in ('get-product-tool','list-product-variants-tool','list-printareas-tool')}
        def call(self,name,args):
            self.calls.append(name)
            assert args=={'product_id':384278}
            if name=='get-product-tool':
                return {'structuredContent':{'id':384278,'title':'SQUARE CERAMIC ORNAMENT',
                    'variants':[{'id':9466761,'sku':'SQUARE/TWO-SIDES'}]}}
            if name=='list-product-variants-tool':
                return {'structuredContent':{'data':[{'id':9466761,'sku':'SQUARE/TWO-SIDES'}]}}
            if name=='list-printareas-tool':
                return {'structuredContent':{'data':[{'id':1106621,'name':'artwork_front',
                    'width':1820,'height':910,'product_id':384278}]}}
        def close(self):pass
    with patch.object(m,'settings',replace(m.settings,
        teeinblue_mcp_token='mock-secret',
        teeinblue_mcp_url='https://api.teeinblue.com/mcp')), patch.object(m,'TeeinblueMCP',MockCatalog):
        result=m.verify_specific_product_base(384278)
    assert result['status']=='product_verified'
    assert result['name_matches_screenshot']
    assert result['variant_id_9466761_found']
    assert not result['variant_sku_10078321_found']
    assert result['printarea_id_1106621_found']
    assert result['printarea_key_artwork_front_found']
    assert result['printarea_dimensions_match']
    assert not result['provider_field_available']
    assert not result['catalog_field_available']
    assert 'mock-secret' not in str(result)

def test_specific_product_base_does_not_confirm_different_product():
    class WrongProduct:
        def __init__(self,client=None):pass
        def initialize(self):pass
        def discovery(self):
            return {key:{} for key in ('get-product-tool','list-product-variants-tool','list-printareas-tool')}
        def call(self,name,args):
            assert name=='get-product-tool'
            return {'structuredContent':{'id':999999,'title':'Other'}}
        def close(self):pass
    with patch.object(m,'settings',replace(m.settings,
        teeinblue_mcp_token='mock-secret',teeinblue_mcp_url='https://api.teeinblue.com/mcp')), patch.object(m,'TeeinblueMCP',WrongProduct):
        result=m.verify_specific_product_base(384278)
    assert result['status']=='product_id_not_verified'
