"""Restricted, read-only Teeinblue product catalog discovery via official MCP.

The Seller Orders API key is NOT automatically reused. A separate MCP token
with mcp:access is required. Although MCP supports write tools, this client
refuses to call anything outside a hard-coded read-only allowlist.
Never logs token, product names, SKU values, provider IDs, or artwork.
"""
from __future__ import annotations
import json
from urllib.parse import urlsplit
import httpx
from .config import settings

READ_TOOLS = frozenset({
    'list-products-tool',
    'get-product-tool',
    'list-product-variants-tool',
    'list-printareas-tool',
    'get-printarea-tool',
})
PROTOCOL = '2025-06-18'
MAX_RESPONSE_SIZE = 2_000_000

class TeeinblueMCPError(Exception):
    pass

def _endpoint():
    raw = (settings.teeinblue_mcp_url or '').strip()
    url = urlsplit(raw)
    if (url.scheme != 'https' or url.hostname not in
            ('api.teeinblue.com', 'mcp.teeinblue.com') or
            url.path != '/mcp' or url.port or url.username or url.password
            or url.query or url.fragment):
        raise TeeinblueMCPError('invalid_mcp_endpoint')
    return raw

def _reply(response, request_id):
    if response.status_code not in (200, 202):
        if response.status_code in (401, 403):
            raise TeeinblueMCPError('mcp_auth_or_scope_denied')
        if response.status_code in (404, 405):
            raise TeeinblueMCPError('mcp_endpoint_or_transport_unavailable')
        raise TeeinblueMCPError('mcp_http_'+str(response.status_code))
    if response.status_code == 202:
        return None
    if len(response.content) > MAX_RESPONSE_SIZE:
        raise TeeinblueMCPError('mcp_response_too_large')
    ctype = response.headers.get('content-type','').lower()
    if 'text/event-stream' in ctype:
        # MCP Streamable HTTP: one JSON-RPC response may arrive in SSE frames.
        candidates=[]
        data=[]
        for line in response.text.splitlines():
            if line.startswith('data:'):
                data.append(line[5:].strip())
            elif not line.strip() and data:
                try:candidates.append(json.loads('\n'.join(data)))
                except (ValueError,TypeError):pass
                data=[]
        if data:
            try:candidates.append(json.loads('\n'.join(data)))
            except (ValueError,TypeError):pass
        payload = next((x for x in candidates if isinstance(x,dict) and x.get('id')==request_id),None)
    else:
        try:payload=response.json()
        except ValueError:raise TeeinblueMCPError('mcp_invalid_response')
    if not isinstance(payload,dict):
        raise TeeinblueMCPError('mcp_missing_rpc_response')
    if payload.get('id') != request_id:
        raise TeeinblueMCPError('mcp_rpc_id_mismatch')
    if payload.get('error'):
        raise TeeinblueMCPError('mcp_rpc_error')
    return payload.get('result') or {}

class TeeinblueMCP:
    def __init__(self, client=None):
        self.client=client or httpx.Client(timeout=22,follow_redirects=False)
        self.owned=client is None
        self.session=''
        self.rpc_id=0
        self.url=_endpoint()
    def close(self):
        if self.owned:self.client.close()
    def request(self,method,params=None,notification=False):
        if method not in ('initialize','notifications/initialized','tools/list','tools/call'):
            raise TeeinblueMCPError('mcp_method_not_allowed')
        if method=='tools/call' and (not isinstance(params,dict)
              or params.get('name') not in READ_TOOLS):
            raise TeeinblueMCPError('mcp_tool_not_allowed')
        payload={'jsonrpc':'2.0','method':method}
        if not notification:
            self.rpc_id+=1
            payload['id']=self.rpc_id
        if params is not None:payload['params']=params
        headers={
            'Authorization':'Bearer '+settings.teeinblue_mcp_token,
            'Accept':'application/json, text/event-stream',
            'Content-Type':'application/json',
            'MCP-Protocol-Version':PROTOCOL,
            'Mcp-Method':method
        }
        if method=='tools/call':headers['Mcp-Name']=params['name']
        if self.session:headers['Mcp-Session-Id']=self.session
        try:
            result=self.client.post(self.url,headers=headers,json=payload)
        except httpx.HTTPError as exc:
            raise TeeinblueMCPError('mcp_network_error') from exc
        if method=='initialize' and result.headers.get('mcp-session-id'):
            self.session=result.headers['mcp-session-id']
        parsed=_reply(result,self.rpc_id if not notification else None)
        return parsed
    def initialize(self):
        result=self.request('initialize',{
            'protocolVersion':PROTOCOL,'capabilities':{},
            'clientInfo':{'name':'warmistry-operations-readonly','version':'1.0.0'}
        })
        if not isinstance(result,dict) or not result.get('protocolVersion'):
            raise TeeinblueMCPError('mcp_initialize_failed')
        self.request('notifications/initialized',notification=True)
    def discovery(self):
        result=self.request('tools/list')
        if not isinstance(result,dict) or not isinstance(result.get('tools'),list):
            raise TeeinblueMCPError('mcp_tools_list_invalid')
        found={}
        for tool in result['tools']:
            if not isinstance(tool,dict) or tool.get('name') not in READ_TOOLS:continue
            inp=tool.get('inputSchema') or {}
            if not isinstance(inp,dict):inp={}
            req=inp.get('required') or []
            prop=inp.get('properties') or {}
            if not isinstance(req,list):req=[]
            if not isinstance(prop,dict):prop={}
            found[tool['name']]={
              'required':sorted(str(x)[:80] for x in req)[:30],
              'properties':sorted(str(x)[:80] for x in prop.keys())[:60]
            }
        return found
    def call(self,name,arguments=None):
        if name not in READ_TOOLS:raise TeeinblueMCPError('mcp_tool_not_allowed')
        result=self.request('tools/call',{'name':name,'arguments':arguments or {}})
        if not isinstance(result,dict) or result.get('isError'):
            raise TeeinblueMCPError('mcp_tool_execution_failed')
        return result

def _json_shapes(result):
    """Structural shape ONLY. Product names, SKUs, IDs and other values never leave memory."""
    obj=result.get('structuredContent')
    if obj is None:
        for p in result.get('content') or []:
            if not isinstance(p,dict) or p.get('type')!='text':continue
            try:obj=json.loads(p.get('text') or '{}')
            except (ValueError,TypeError):continue
            if isinstance(obj,(dict,list)):break
    if isinstance(obj,dict):
        keys=sorted(str(x)[:100] for x in obj.keys())[:80]
        sample=None
        for value in obj.values():
            if isinstance(value,list) and value and isinstance(value[0],dict):
                sample=value[0];break
        if sample is None and isinstance(obj.get('data'),dict):
            sample=obj['data']
        return {'result_kind':'object','keys':keys,
                'product_fields':sorted(str(x)[:100] for x in sample.keys())[:80] if sample else []}
    if isinstance(obj,list):
        sample=next((x for x in obj if isinstance(x,dict)),None)
        return {'result_kind':'array','nonempty':bool(obj),
                'product_fields':sorted(str(x)[:100] for x in sample.keys())[:80] if sample else []}
    return {'result_kind':'unknown'}

def _payload_object(response):
    obj=response.get('structuredContent')
    if obj is not None:
        return obj
    for section in response.get('content') or []:
        if not isinstance(section,dict) or section.get('type')!='text':
            continue
        try:
            value=json.loads(section.get('text') or 'null')
            if isinstance(value,(dict,list)):
                return value
        except (TypeError,ValueError):
            pass
    return None

def _first_id(response):
    obj=_payload_object(response)
    if isinstance(obj,dict):
        rows=obj.get('data') or obj.get('products') or obj.get('items')
        if isinstance(rows,dict):
            rows=rows.get('products') or rows.get('items') or []
    else:
        rows=obj
    if not isinstance(rows,list):
        return None
    for record in rows[:5]:
        if isinstance(record,dict):
            value=record.get('id')
            if isinstance(value,int) and value>0:
                return value
            if isinstance(value,str) and value.strip() and len(value)<80:
                return value.strip()
    return None

def _nested_key_names(response):
    obj=_payload_object(response)
    root=obj.get('data',obj) if isinstance(obj,dict) else obj
    if isinstance(root,list):
        root=next((r for r in root if isinstance(r,dict)),None)
    if not isinstance(root,dict):
        return {}
    out={}
    for key,value in root.items():
        name=str(key)[:70]
        if isinstance(value,dict):
            out[name]=sorted(str(k)[:70] for k in value.keys())[:50]
        elif isinstance(value,list) and value and isinstance(value[0],dict):
            out[name]=sorted(str(k)[:70] for k in value[0].keys())[:50]
    return dict(list(out.items())[:30])

def verify_product_catalog(client=None):
    if not settings.teeinblue_mcp_token:
        return {'status':'missing_mcp_access_token','tools':{}}
    if not settings.teeinblue_mcp_url:
        return {'status':'missing_mcp_endpoint','tools':{}}
    api=TeeinblueMCP(client)
    try:
        api.initialize()
        found=api.discovery()
        status='tools_discovered' if 'list-products-tool' in found and 'get-product-tool' in found else 'read_tools_unavailable'
        result={'status':status,'tools':found}
        if 'list-products-tool' in found:
            if not found['list-products-tool']['required']:
                reply=api.call('list-products-tool')
                result['list_products']={'status':'called','shape':_json_shapes(reply)}
                product_id=_first_id(reply)
                if product_id is not None and 'get-product-tool' in found:
                    try:
                        detail=api.call('get-product-tool',{'product_id':product_id})
                        result['get_product']={'status':'called','shape':_json_shapes(detail),
                            'nested_fields':_nested_key_names(detail)}
                    except TeeinblueMCPError as exc:
                        result['get_product']={'status':str(exc)[:100]}
                if product_id is not None and 'list-product-variants-tool' in found:
                    try:
                        variants=api.call('list-product-variants-tool',{'product_id':product_id})
                        result['product_variants']={'status':'called','shape':_json_shapes(variants),
                            'nested_fields':_nested_key_names(variants)}
                    except TeeinblueMCPError as exc:
                        result['product_variants']={'status':str(exc)[:100]}
                if product_id is not None and 'list-printareas-tool' in found:
                    try:
                        areas=api.call('list-printareas-tool',{'product_id':product_id})
                        result['product_printareas']={'status':'called','shape':_json_shapes(areas)}
                    except TeeinblueMCPError as exc:
                        result['product_printareas']={'status':str(exc)[:100]}
            else:
                result['list_products']={'status':'requires_arguments',
                                        'required':found['list-products-tool']['required']}
        return result
    finally:
        api.close()
