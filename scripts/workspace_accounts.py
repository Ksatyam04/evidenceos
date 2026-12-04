"""Create a local account with its own workspace through the migration identity."""

from getpass import GetPassWarning, getpass
import sys
import warnings

from backend.app.workspace import EMAIL, proof
from scripts.database import Database
from scripts.project import ProbeError


def provision_account(db, schema, email, workspace, password):
    if len(email) > 254 or not EMAIL.fullmatch(email) or "\x00" in email:
        raise ProbeError("enter a valid email address")
    if not 1 <= len(workspace) <= 120 or "\x00" in workspace:
        raise ProbeError("enter a workspace name between 1 and 120 characters")
    if not 12 <= len(password) <= 128:
        raise ProbeError("enter a password between 12 and 128 characters")

    db.execute("create local account and workspace (an existing email is refused)", db.owner, schema, """
        BEGIN;
        SET LOCAL search_path TO :"target_schema", pg_temp;
        SELECT EXISTS (
            SELECT 1 FROM evidence_schema_migrations WHERE version = '0004_workspace_sessions'
        ) AS workspace_migrated \\gset
        \\if :workspace_migrated
        WITH account AS (
            INSERT INTO users (email, password_hash) VALUES (:'email', :'proof') RETURNING id
        ), workspace AS (
            INSERT INTO tenants (name) VALUES (:'workspace_name') RETURNING id
        )
        INSERT INTO memberships (tenant_id, user_id, role)
        SELECT workspace.id, account.id, 'owner' FROM workspace CROSS JOIN account;
        \\else
        DO $$ BEGIN RAISE EXCEPTION 'E03 migration required'; END $$;
        \\endif
        COMMIT;
        """, email=email, proof=proof(password), workspace_name=workspace)


def provision_local():
    if not sys.stdin.isatty():
        raise ProbeError("provision-local requires an interactive terminal")
    email = input("New account email: ").strip()
    workspace = input("New workspace name: ").strip()
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        try:
            password = getpass("New password: ")
            confirmation = getpass("Confirm password: ")
        except GetPassWarning:
            raise ProbeError("password entry requires a terminal that can hide input") from None
    if password != confirmation:
        raise ProbeError("passwords do not match")
    provision_account(Database(), "public", email, workspace, password)
    print("Created a local account and workspace.")
