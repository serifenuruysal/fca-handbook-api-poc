-- ============================================================================
-- FCA Handbook API Compliance Diff & Audit Trail PoC Schema (PostgreSQL 13+)
-- ============================================================================

-- 1. ENUM Types
CREATE TYPE review_status AS ENUM (
    'pending_review',
    'in_progress',
    'reviewed_no_action',
    'action_required',
    'resolved'
);

CREATE TYPE audit_event_type AS ENUM (
    'RULE_INGESTED',
    'DIFF_DETECTED',
    'CONTROL_IMPACTED',
    'AI_SUMMARY_GENERATED',
    'COMPLIANCE_REVIEWED'
);

-- ============================================================================
-- LAYER 1: Immutable Snapshot Archive (Append-Only)
-- ============================================================================
CREATE TABLE fca_rule_snapshots (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    rule_ref        VARCHAR(100) NOT NULL,          -- e.g. 'COBS 4.2.1R'
    module_code     VARCHAR(20) NOT NULL,           -- e.g. 'COBS', 'SYSC', 'PRIN'
    version_number  INTEGER NOT NULL,               -- Monotonic version per rule_ref
    content_hash    CHAR(64) NOT NULL,              -- SHA-256 hash of normalized text
    raw_text        TEXT NOT NULL,                  -- Cleaned rule text
    raw_payload     JSONB NOT NULL,                 -- Original API JSON payload
    effective_from  TIMESTAMPTZ,                    -- Effective date from FCA API
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_rule_version UNIQUE (rule_ref, version_number),
    CONSTRAINT uq_rule_hash UNIQUE (rule_ref, content_hash)
);

CREATE INDEX idx_snapshots_rule_ref_latest ON fca_rule_snapshots (rule_ref, version_number DESC);
CREATE INDEX idx_snapshots_module ON fca_rule_snapshots (module_code);
CREATE INDEX idx_snapshots_payload_gin ON fca_rule_snapshots USING GIN (raw_payload);

-- ============================================================================
-- LAYER 2: Internal Policy & Control Mapping (Traceability)
-- ============================================================================
CREATE TABLE internal_controls (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    control_code    VARCHAR(50) NOT NULL UNIQUE,    -- e.g. 'POL-102'
    title           VARCHAR(255) NOT NULL,
    owner_team      VARCHAR(100) NOT NULL,
    description     TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE rule_control_mappings (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    rule_ref        VARCHAR(100) NOT NULL,
    control_id      UUID NOT NULL REFERENCES internal_controls(id) ON DELETE RESTRICT,
    rationale       TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_rule_control UNIQUE (rule_ref, control_id)
);

CREATE INDEX idx_mappings_rule_ref ON rule_control_mappings (rule_ref);

-- ============================================================================
-- LAYER 3: Rule-Level Diff & Grounded AI Summary
-- ============================================================================
CREATE TABLE rule_changes (
    id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    rule_ref             VARCHAR(100) NOT NULL,
    previous_snapshot_id UUID REFERENCES fca_rule_snapshots(id) ON DELETE RESTRICT,
    current_snapshot_id  UUID NOT NULL REFERENCES fca_rule_snapshots(id) ON DELETE RESTRICT,
    diff_text            TEXT NOT NULL,

    ai_summary           JSONB,
    ai_model_version     VARCHAR(100),

    status               review_status NOT NULL DEFAULT 'pending_review',
    reviewed_by          VARCHAR(150),
    reviewed_at          TIMESTAMPTZ,
    detected_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_changes_status ON rule_changes (status);
CREATE INDEX idx_changes_rule_ref ON rule_changes (rule_ref);

-- ============================================================================
-- LAYER 4: Event-Driven Audit Trail (Append-Only)
-- ============================================================================
CREATE TABLE audit_events (
    id              BIGSERIAL PRIMARY KEY,
    event_type      audit_event_type NOT NULL,
    rule_ref        VARCHAR(100),
    rule_change_id  UUID REFERENCES rule_changes(id) ON DELETE RESTRICT,
    control_id      UUID REFERENCES internal_controls(id) ON DELETE RESTRICT,
    actor           VARCHAR(150) NOT NULL,
    metadata        JSONB NOT NULL DEFAULT '{}',
    occurred_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_audit_event_type ON audit_events (event_type);
CREATE INDEX idx_audit_rule_change ON audit_events (rule_change_id);
CREATE INDEX idx_audit_occurred_at ON audit_events (occurred_at DESC);

-- ============================================================================
-- Database-Level Immutability Triggers
-- ============================================================================
CREATE OR REPLACE FUNCTION prevent_modification()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'This table is append-only. UPDATE or DELETE operations are prohibited.';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_immutable_snapshots
BEFORE UPDATE OR DELETE ON fca_rule_snapshots
FOR EACH ROW EXECUTE FUNCTION prevent_modification();

CREATE TRIGGER trg_immutable_audit
BEFORE UPDATE OR DELETE ON audit_events
FOR EACH ROW EXECUTE FUNCTION prevent_modification();

-- ============================================================================
-- Sample Internal Controls & Mappings (Demo Traceability)
-- ============================================================================
INSERT INTO internal_controls (control_code, title, owner_team, description)
VALUES
    ('POL-102', 'Financial Promotion Sign-off Checklist', 'Marketing Compliance', 'Mandatory compliance review for all retail customer communications and financial promotions.'),
    ('POL-205', 'Fair Value Assessment Framework', 'Product Governance', 'Retail product pricing and value assessment framework under Consumer Duty.')
ON CONFLICT (control_code) DO NOTHING;

INSERT INTO rule_control_mappings (rule_ref, control_id, rationale)
SELECT 'COBS 4.2.1R', id, 'Fair, clear and not misleading communication obligations directly impact marketing sign-off procedures.'
FROM internal_controls WHERE control_code = 'POL-102'
ON CONFLICT (rule_ref, control_id) DO NOTHING;

INSERT INTO rule_control_mappings (rule_ref, control_id, rationale)
SELECT 'PRIN 2A.4.1R', id, 'Consumer Duty price and value rules directly govern annual fair value assessments.'
FROM internal_controls WHERE control_code = 'POL-205'
ON CONFLICT (rule_ref, control_id) DO NOTHING;
