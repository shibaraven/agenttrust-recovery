-- AgentTrust Recovery / operation-core  contract 1.1
-- SPEC v1.1 §4, §7, §8, Appendix F. Every value is bound as a parameter by the application.

CREATE TABLE catalog_items (
    item_id           text PRIMARY KEY CHECK (item_id ~ '^[A-Z0-9-]{1,40}$'),
    name              text NOT NULL,
    unit_price_minor  integer NOT NULL CHECK (unit_price_minor > 0),
    currency          text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
    max_quantity      integer NOT NULL CHECK (max_quantity BETWEEN 1 AND 100),
    active            boolean NOT NULL DEFAULT true
);

-- Permanent guard row: the common lock for propose/approve/commit/void (§7).
CREATE TABLE operation_keys (
    tenant_id          text NOT NULL,
    operation_id       uuid NOT NULL,
    owner_id           text NOT NULL,
    channel            text NOT NULL CHECK (channel IN ('browser_runtime', 'voice_dtmf')),
    policy_id          text NOT NULL,
    call_id            uuid NULL,
    action             text NOT NULL CHECK (action IN ('create_demo_order', 'ticket_new')),
    action_origin      text NOT NULL,
    contract_version   text NOT NULL,
    proposal_revision  integer NOT NULL CHECK (proposal_revision = 1),
    request_digest     text NOT NULL CHECK (request_digest ~ '^[0-9a-f]{64}$'),
    action_digest      text NOT NULL CHECK (action_digest ~ '^[0-9a-f]{64}$'),
    canonical_request  text NOT NULL,          -- exact RFC 8785 bytes that action_digest covers
    created_at         timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (tenant_id, operation_id),
    CHECK ((channel = 'voice_dtmf') = (call_id IS NOT NULL))
);
CREATE INDEX operation_keys_owner_page
    ON operation_keys (tenant_id, owner_id, created_at DESC, operation_id DESC);

CREATE TABLE operations (
    tenant_id       text NOT NULL,
    operation_id    uuid NOT NULL,
    state           text NOT NULL CHECK (state IN ('PENDING', 'COMMITTED', 'TERMINAL_REJECTED')),
    version         integer NOT NULL CHECK (version >= 1),
    reason          text NULL,
    receipt_id      uuid NULL UNIQUE,
    receipt         jsonb NULL,
    decided_at      timestamptz NULL,
    PRIMARY KEY (tenant_id, operation_id),
    FOREIGN KEY (tenant_id, operation_id) REFERENCES operation_keys (tenant_id, operation_id),
    CHECK ((state = 'PENDING') = (receipt IS NULL)),
    CHECK ((state = 'PENDING') = (decided_at IS NULL)),
    CHECK ((state = 'PENDING') = (receipt_id IS NULL))
);

CREATE TABLE approvals (
    approval_id        uuid PRIMARY KEY,
    tenant_id          text NOT NULL,
    operation_id       uuid NOT NULL,
    proposal_revision  integer NOT NULL,
    action_digest      text NOT NULL,
    approver_id        text NOT NULL,
    context            jsonb NOT NULL,
    policy_id          text NOT NULL,
    approved_at        timestamptz NOT NULL,
    expires_at         timestamptz NOT NULL,
    revoked_at         timestamptz NULL,
    revoke_reason      text NULL,
    FOREIGN KEY (tenant_id, operation_id) REFERENCES operation_keys (tenant_id, operation_id),
    -- One approval per operation, ever: an expired or revoked approval is never renewed (§6).
    UNIQUE (tenant_id, operation_id),
    CHECK (expires_at > approved_at)
);

CREATE SEQUENCE mock_order_number START 10001;
CREATE TABLE mock_orders (
    order_id          text PRIMARY KEY,
    tenant_id         text NOT NULL,
    operation_id      uuid NOT NULL,
    item_id           text NOT NULL,
    quantity          integer NOT NULL,
    unit_price_minor  integer NOT NULL,
    total_minor       integer NOT NULL,
    currency          text NOT NULL,
    created_at        timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (tenant_id, operation_id),
    FOREIGN KEY (tenant_id, operation_id) REFERENCES operation_keys (tenant_id, operation_id),
    CHECK (total_minor = unit_price_minor * quantity)
);

CREATE TABLE audit_events (
    event_id            bigserial PRIMARY KEY,
    tenant_id           text NOT NULL,
    operation_id        uuid NULL,
    actor               text NOT NULL,
    event               text NOT NULL,
    phase               text NULL,
    runtime_request_id  text NULL,
    detail              jsonb NOT NULL DEFAULT '{}'::jsonb,
    at                  timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX audit_events_op ON audit_events (tenant_id, operation_id, event_id);

CREATE TABLE runtime_invocations (
    tenant_id                 text NOT NULL,
    action_origin             text NOT NULL,
    runtime_action_name       text NOT NULL,
    runtime_request_id        text NOT NULL CHECK (char_length(runtime_request_id) BETWEEN 1 AND 200),
    operation_id              uuid NOT NULL,
    runtime_arguments_digest  text NOT NULL,
    proposal_revision         integer NOT NULL,
    action_digest             text NOT NULL,
    actor                     text NOT NULL,
    created_at                timestamptz NOT NULL DEFAULT clock_timestamp(),
    receipt_id                uuid NULL,
    PRIMARY KEY (tenant_id, action_origin, runtime_action_name, runtime_request_id)
);

CREATE TABLE sessions (
    token_hash   text PRIMARY KEY,
    tenant_id    text NOT NULL,
    subject_id   text NOT NULL,
    roles        text[] NOT NULL,
    csrf_token   text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at   timestamptz NOT NULL
);

-- Fixed, isolated fault scenarios (§10, §14). No arbitrary SQL, URL or delay parameters.
CREATE TABLE fault_arms (
    arm_id        bigserial PRIMARY KEY,
    tenant_id     text NOT NULL,
    scenario_id   text NOT NULL CHECK (scenario_id IN ('commit_response_lost', 'commit_stalled_before_lock')),
    operation_id  uuid NULL,
    armed_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    consumed_at   timestamptz NULL,
    released_at   timestamptz NULL
);

-- ---------------------------------------------------------------------------
-- Immutability guards (the database role used by the API cannot bypass triggers).
-- ---------------------------------------------------------------------------
CREATE FUNCTION at_forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'immutable table %: % refused', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'restrict_violation';
END $$;

CREATE TRIGGER operation_keys_immutable BEFORE UPDATE OR DELETE ON operation_keys
    FOR EACH ROW EXECUTE FUNCTION at_forbid_change();
CREATE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION at_forbid_change();
CREATE TRIGGER mock_orders_immutable BEFORE UPDATE OR DELETE ON mock_orders
    FOR EACH ROW EXECUTE FUNCTION at_forbid_change();

CREATE FUNCTION at_operations_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'operations rows are never deleted' USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.state <> 'PENDING' THEN
        RAISE EXCEPTION 'terminal state is irreversible (%)', OLD.state USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.tenant_id <> OLD.tenant_id OR NEW.operation_id <> OLD.operation_id THEN
        RAISE EXCEPTION 'operation key is immutable' USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.version <> OLD.version + 1 THEN
        RAISE EXCEPTION 'version must increase by one' USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER operations_guard BEFORE UPDATE OR DELETE ON operations
    FOR EACH ROW EXECUTE FUNCTION at_operations_guard();

CREATE FUNCTION at_approvals_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'approvals are never deleted' USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.revoked_at IS NOT NULL THEN
        RAISE EXCEPTION 'revoked approval is final' USING ERRCODE = 'restrict_violation';
    END IF;
    IF (NEW.approval_id, NEW.tenant_id, NEW.operation_id, NEW.proposal_revision, NEW.action_digest,
        NEW.approver_id, NEW.context, NEW.policy_id, NEW.approved_at, NEW.expires_at)
       IS DISTINCT FROM
       (OLD.approval_id, OLD.tenant_id, OLD.operation_id, OLD.proposal_revision, OLD.action_digest,
        OLD.approver_id, OLD.context, OLD.policy_id, OLD.approved_at, OLD.expires_at) THEN
        RAISE EXCEPTION 'only revocation may change an approval' USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER approvals_guard BEFORE UPDATE OR DELETE ON approvals
    FOR EACH ROW EXECUTE FUNCTION at_approvals_guard();

CREATE FUNCTION at_invocations_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'runtime invocations are never deleted' USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.receipt_id IS NOT NULL OR
       (NEW.tenant_id, NEW.action_origin, NEW.runtime_action_name, NEW.runtime_request_id, NEW.operation_id,
        NEW.runtime_arguments_digest, NEW.proposal_revision, NEW.action_digest, NEW.actor, NEW.created_at)
       IS DISTINCT FROM
       (OLD.tenant_id, OLD.action_origin, OLD.runtime_action_name, OLD.runtime_request_id, OLD.operation_id,
        OLD.runtime_arguments_digest, OLD.proposal_revision, OLD.action_digest, OLD.actor, OLD.created_at) THEN
        RAISE EXCEPTION 'runtime invocation binding is immutable' USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER runtime_invocations_guard BEFORE UPDATE OR DELETE ON runtime_invocations
    FOR EACH ROW EXECUTE FUNCTION at_invocations_guard();
