"""Staff-authorized CSV export of customer records."""
import csv
from io import StringIO

from fastapi.responses import Response
from sqlalchemy import select

from .models import Customer


def csv_text(value):
    text = str(value or '')
    if text.startswith(('\t', '\n', '\r')) or text.lstrip().startswith(('=', '+', '-', '@')):
        return "'" + text
    return text


def export_customers_csv(db, full_contacts):
    output = StringIO(newline='')
    writer = csv.writer(output)
    header = ['Customer ID', 'Name', 'Created']
    if full_contacts:
        header.extend(['Email', 'Phone'])
    writer.writerow(header)
    for customer in db.scalars(select(Customer).order_by(Customer.id).execution_options(yield_per=500)):
        row = [customer.id, customer.name, customer.created_at.isoformat() if customer.created_at else '']
        if full_contacts:
            row.extend([customer.email, customer.phone])
        writer.writerow(csv_text(value) for value in row)
    return Response(output.getvalue(), media_type='text/csv',
                    headers={'Content-Disposition':'attachment; filename="warmistry-customers.csv"'})
