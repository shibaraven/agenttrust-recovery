-- Synthetic catalog (fixtures/catalog.json mirrors it). Prices are integer minor units (JPY).
INSERT INTO catalog_items (item_id, name, unit_price_minor, currency, max_quantity, active) VALUES
    ('FILTER-01', 'HEPA filter cartridge (synthetic)', 1500, 'JPY', 100, true),
    ('GLOVE-02',  'Nitrile gloves, box of 100 (synthetic)', 980, 'JPY', 50, true),
    ('LABEL-03',  'Thermal shipping labels, roll (synthetic)', 2400, 'JPY', 20, true),
    ('TAPE-04',   'Packing tape 48mm, 6 rolls (synthetic)', 1320, 'JPY', 30, true),
    ('OLD-99',    'Discontinued item (synthetic)', 500, 'JPY', 10, false);

-- Least-privilege application role: no DELETE / TRUNCATE anywhere (§7, §10).
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agenttrust_app') THEN
        CREATE ROLE agenttrust_app LOGIN;
    END IF;
END $$;
GRANT SELECT ON catalog_items TO agenttrust_app;
-- UPDATE on operation_keys is needed only for SELECT ... FOR UPDATE; the immutability trigger refuses real updates.
GRANT SELECT, INSERT, UPDATE ON operation_keys TO agenttrust_app;
GRANT SELECT, INSERT ON mock_orders, audit_events TO agenttrust_app;
GRANT SELECT, INSERT, UPDATE ON operations, approvals, runtime_invocations, fault_arms TO agenttrust_app;
GRANT SELECT, INSERT, UPDATE ON sessions TO agenttrust_app;
GRANT USAGE ON SEQUENCE mock_order_number, audit_events_event_id_seq, fault_arms_arm_id_seq TO agenttrust_app;
REVOKE DELETE, TRUNCATE ON ALL TABLES IN SCHEMA public FROM agenttrust_app;
