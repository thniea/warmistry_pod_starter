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
                {'name':'get-product-tool','inputSchema':{'required':['id'],'properties':{'id':{}}}},
                {'name':'delete-product-tool','inputSchema':{}}]}
        else:
            assert json['method']=='tools/call'
            assert json['params']['name']=='list-products-tool'
            data={'structuredContent':{'products':[{'sku':'sample-sku','provider':'sample-provider'}]}}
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
    assert fake.calls==['initialize','notifications/initialized','tools/list','tools/call']
    with patch.object(m,'settings',setting):
        with pytest.raises(m.TeeinblueMCPError):
            m.TeeinblueMCP(fake).call('delete-product-tool')

def test_requires_separate_mcp_access():
    setting=replace(m.settings,teeinblue_mcp_token='')
    with patch.object(m,'settings',setting):
        assert m.verify_product_catalog()['status']=='missing_mcp_access_token'
