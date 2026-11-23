from dataclasses import replace
from unittest.mock import patch
from app import teeinblue_crosswalk as c

class FakeCatalog:
    def __init__(self,client=None):self.calls=[]
    def initialize(self):pass
    def discovery(self):
        return {x:{} for x in ('list-products-tool','get-product-tool','list-product-variants-tool','list-printareas-tool')}
    def call(self,name,args):
        self.calls.append((name,args))
        if name=='list-products-tool':
            assert args['search']=='Round Ceramic'
            return {'structuredContent':{'data':[
                {'id':50001,'title':'Round Ceramic'},
                {'id':50002,'title':'Round Ceramic'},
                {'id':50003,'title':'Another Product'},
            ]}}
        pid=args['product_id']
        if name=='get-product-tool':
            return {'structuredContent':{'id':pid,'title':'Round Ceramic'}}
        if name=='list-product-variants-tool':
            return {'structuredContent':{'data':[{'id':9340039 if pid==50002 else 34,
                  'sku':'10017849' if pid==50002 else 'unrelated'}]}}
        if name=='list-printareas-tool':
            return {'structuredContent':{'data':[
                {'id':1086348,'name':'artwork_front','width':898,'height':898},
                {'id':1086349,'name':'artwork_back','width':898,'height':898}
            ]}}
        raise AssertionError(name)
    def close(self):pass

def _input():
    return {'title':'Round Ceramic','campaign_sku':'4nv_1020387_9340039',
            'fulfilled_sku':'10017849','expected_areas':{
               'artwork_front':{'id':1086348,'width':898,'height':898},
               'artwork_back':{'id':1086349,'width':898,'height':898}}}

def test_campaign_sku_variant_id_not_fulfilled_sku():
    assert c.parse_shopify_campaign_sku('4nv_1020387_9340039')=={
        'campaign_id':'1020387','tib_variant_id':'9340039'}
    assert c.parse_shopify_campaign_sku('10017849') is None
    assert c.parse_shopify_campaign_sku('4nv_1020387_9340039-other') is None

def test_unique_exact_match_and_both_printareas():
    cfg=replace(c.settings,teeinblue_mcp_token='mock-token',
                teeinblue_mcp_url='https://api.teeinblue.com/mcp')
    mock=FakeCatalog()
    with patch.object(c,'settings',cfg),patch.object(c,'TeeinblueMCP',lambda client:mock):
        result=c.verify_campaign_variant(client=object(),**_input())
    assert result['status']=='linked_product_base_verified'
    assert result['product_base_id']==50002
    assert result['variant_id']==9340039
    assert result['verified_printareas']==['artwork_back','artwork_front']
    assert 'mock-token' not in str(result)

def test_mismatched_back_printarea_refuses_link():
    cfg=replace(c.settings,teeinblue_mcp_token='mock-token',
                teeinblue_mcp_url='https://api.teeinblue.com/mcp')
    params=_input()
    params['expected_areas']['artwork_back']['id']=991199
    with patch.object(c,'settings',cfg),patch.object(c,'TeeinblueMCP',lambda client:FakeCatalog()):
        result=c.verify_campaign_variant(client=object(),**params)
    assert result['status']=='variant_or_printareas_do_not_match'
