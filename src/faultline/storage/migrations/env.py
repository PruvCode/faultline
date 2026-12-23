"""Alembic environment. FAULTLINE passes its live connection in; there is no ini file."""

from alembic import context

from faultline.storage.schema import metadata

connection = context.config.attributes["connection"]
context.configure(connection=connection, target_metadata=metadata, render_as_batch=True)
with context.begin_transaction():
    context.run_migrations()
