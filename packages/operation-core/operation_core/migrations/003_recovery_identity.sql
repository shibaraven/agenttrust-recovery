-- Private recovery credentials are hashed; never put them in operation data or audit.
CREATE TABLE sandbox_identities (
    recovery_hash text PRIMARY KEY,
    tenant_id text NOT NULL UNIQUE,
    subject_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
GRANT SELECT, INSERT ON sandbox_identities TO agenttrust_app;
CREATE TRIGGER sandbox_identities_immutable BEFORE UPDATE OR DELETE ON sandbox_identities
    FOR EACH ROW EXECUTE FUNCTION at_forbid_change();

CREATE TABLE release_contract (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    contract_version text NOT NULL,
    action_registry text NOT NULL
);
INSERT INTO release_contract VALUES (true, '1.1', 'agenttrust-actions-1.2.0');
GRANT SELECT ON release_contract TO agenttrust_app;
