"""Initialize/migrate stats and synchronize its dedicated FrontOffice client."""
import sys
from pathlib import Path

sys.path.insert(0, '/app')

from flask_migrate import stamp, upgrade
from sqlalchemy import inspect

from app import application
from statsservice.bootstrap import db
from statsservice.models import Client
from statsservice.models.client import ROLE_USER


with application.app_context():
    tables = inspect(db.engine).get_table_names()
    # v0.6.0's migration env passes this URL through ConfigParser. Escape its
    # percent interpolation only during Alembic; SQLAlchemy uses the actual URL.
    database_uri = application.config['SQLALCHEMY_DATABASE_URI']
    application.config['SQLALCHEMY_DATABASE_URI'] = database_uri.replace('%', '%%')
    try:
        if not tables:
            db.create_all()
            stamp(directory='/app/migrations')
        else:
            upgrade(directory='/app/migrations')
    finally:
        application.config['SQLALCHEMY_DATABASE_URI'] = database_uri

    token = Path('/run/secrets/stats_api_key').read_text()
    client = Client.query.filter_by(name='monarc-frontoffice').first()
    token_owner = Client.query.filter_by(token=token).first()
    if token_owner is not None and token_owner != client:
        raise RuntimeError('The configured stats token belongs to another client.')
    if client is None:
        client = Client(name='monarc-frontoffice', role=ROLE_USER, token=token)
        db.session.add(client)
    else:
        if client.role != ROLE_USER or not client.is_active:
            raise RuntimeError('The managed FrontOffice stats client must be an active ordinary user.')
        client.token = token
    db.session.commit()
    print('Stats migrations and FrontOffice client initialization completed.')
