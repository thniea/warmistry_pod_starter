from html.parser import HTMLParser

import pytest

from app.db import SessionLocal
from app.ingestion import record_order
from app.order_list import line_options
from app.source_routing import directory, store_directory


@pytest.mark.parametrize(('title', 'route', 'expected'), [
    ('', {'name':'Glass Heart Ornament Dreamship', 'variant':['1','2','Glass','3x3']}, ('3x3','Heart')),
    ('Round Ceramic / Default / CIRCLE/TWO SIDES', None, ('CIRCLE/TWO SIDES','Round')),
    ('Blue / 3x3', None, ('3x3','')),
    ('Blue / XL', None, ('XL','')),
    ('One size / Heart', None, ('One size','Heart')),
    ('Heart or Rectangle', None, ('','')),
    ('Default Title', {'changed':True,'name':'Heart','variant':['1','2','Glass','3x3']}, ('','')),
    ('Default Title', None, ('','')),
])
def test_line_options_follow_source(title, route, expected):
    assert line_options(title, route) == expected


class OrderGrid(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr' and 'data-order-row' in dict(attrs):
            self.row = []
            self.rows.append(self.row)
        if tag == 'td' and self.row is not None:
            self.cell = []
            self.row.append(self.cell)

    def handle_endtag(self, tag):
        if tag == 'td':
            self.cell = None
        if tag == 'tr':
            self.row = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def test_multi_variant_grid_keeps_each_quantity_with_its_variant(auth):
    client, _ = auth
    with SessionLocal.begin() as db:
        base = dict(base='111', provider='Dreamship', code='GLASS', name='Glass Heart Ornament',
                    variants=[['12','102','Glass','3x3']], areas=[['1','front','Front','945','886','300']])
        store_directory(db, directory([base]))
        record_order(db, dict(id='order-set', name='#DEMO', line_items=[
            dict(id='A',title='Keepsake',sku='4nv_100_12',quantity=3,fulfillable_quantity=0),
            dict(id='B',title='Keepsake',sku='older-sku',quantity=2,variant_title='Round Ceramic / Default / CIRCLE/TWO SIDES'),
        ]))
    response = client.get('/orders', params={'q':'#DEMO'})
    assert response.status_code == 200
    grid = OrderGrid()
    grid.feed(response.text)
    rows = [[''.join(cell).strip() for cell in row] for row in grid.rows]
    assert len(rows) == 2
    for row, wanted in zip(rows, [('3','3x3','Heart'), ('2','CIRCLE/TWO SIDES','Round')]):
        product = row.index('Keepsake')
        assert tuple(row[product + 1:product + 4]) == wanted
    assert response.text.count('data-order-link ') == 1
    assert 'Showing 1 of 1 orders' in response.text
