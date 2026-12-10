CREATE TABLE financial.company (
    company_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    market text NOT NULL CHECK (market ~ '^[A-Z0-9]+$'),
    ticker text NOT NULL CHECK (ticker ~ '^[A-Z0-9]+([.-][A-Z0-9]+)*$'),
    display_name text,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (market, ticker)
);

CREATE TABLE financial.refresh_run (
    run_id uuid PRIMARY KEY,
    company_id bigint NOT NULL REFERENCES financial.company,
    provider text NOT NULL CHECK (provider <> ''),
    frequency text NOT NULL CHECK (frequency = 'quarterly'),
    source_market text NOT NULL CHECK (source_market <> ''),
    source_ticker text NOT NULL CHECK (source_ticker <> ''),
    trigger text NOT NULL CHECK (trigger IN ('manual', 'request')),
    started_at timestamptz NOT NULL,
    lease_expires_at timestamptz NOT NULL CHECK (lease_expires_at > started_at),
    completed_at timestamptz,
    retrieved_at timestamptz,
    status text NOT NULL CHECK (status IN ('running', 'success', 'partial_success', 'failed', 'interrupted')),
    error_code text,
    error_message text CHECK (length(error_message) <= 200),
    CHECK ((status = 'running') = (completed_at IS NULL)),
    CHECK (status NOT IN ('success', 'partial_success') OR retrieved_at IS NOT NULL),
    UNIQUE (company_id, provider, frequency, run_id)
);

CREATE UNIQUE INDEX refresh_run_active
    ON financial.refresh_run (company_id, provider, frequency)
    WHERE status = 'running';
CREATE INDEX refresh_run_history
    ON financial.refresh_run (company_id, provider, frequency, started_at DESC, run_id);

CREATE TABLE financial.statement_revision (
    revision_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    company_id bigint NOT NULL,
    provider text NOT NULL,
    frequency text NOT NULL,
    statement_type text NOT NULL CHECK (statement_type IN ('income_statement', 'balance_sheet', 'cash_flow_statement')),
    hash_version integer NOT NULL CHECK (hash_version > 0),
    content_hash text NOT NULL CHECK (content_hash ~ '^[a-f0-9]{64}$'),
    source_url text NOT NULL CHECK (source_url LIKE 'https://stockanalysis.com/%'),
    parser_version text NOT NULL,
    currency text,
    scale text,
    fiscal_year text,
    table_layout jsonb NOT NULL CHECK (jsonb_typeof(table_layout) = 'array'),
    first_seen_run_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (company_id, provider, frequency, first_seen_run_id)
        REFERENCES financial.refresh_run (company_id, provider, frequency, run_id),
    UNIQUE (company_id, provider, frequency, statement_type, hash_version, content_hash),
    UNIQUE (company_id, provider, frequency, statement_type, revision_id)
);

CREATE TABLE financial.refresh_statement (
    company_id bigint NOT NULL,
    provider text NOT NULL,
    frequency text NOT NULL,
    statement_type text NOT NULL CHECK (statement_type IN ('income_statement', 'balance_sheet', 'cash_flow_statement')),
    run_id uuid NOT NULL,
    request_order integer NOT NULL CHECK (request_order >= 0),
    acquisition_outcome text NOT NULL DEFAULT 'pending'
        CHECK (acquisition_outcome IN ('pending', 'succeeded', 'failed', 'skipped')),
    publication_outcome text NOT NULL DEFAULT 'pending'
        CHECK (publication_outcome IN ('pending', 'accepted', 'rejected', 'skipped')),
    revision_id bigint,
    observation_count integer NOT NULL DEFAULT 0 CHECK (observation_count >= 0),
    source_url text CHECK (source_url LIKE 'https://stockanalysis.com/%'),
    quality_summary jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(quality_summary) = 'object'),
    error_code text,
    error_message text CHECK (length(error_message) <= 200),
    retryable boolean,
    http_status integer CHECK (http_status BETWEEN 100 AND 599),
    PRIMARY KEY (company_id, provider, frequency, statement_type, run_id),
    UNIQUE (run_id, request_order),
    FOREIGN KEY (company_id, provider, frequency, run_id)
        REFERENCES financial.refresh_run (company_id, provider, frequency, run_id),
    FOREIGN KEY (company_id, provider, frequency, statement_type, revision_id)
        REFERENCES financial.statement_revision (company_id, provider, frequency, statement_type, revision_id),
    CHECK ((publication_outcome = 'accepted') = (revision_id IS NOT NULL)),
    CHECK ((acquisition_outcome = 'pending' AND publication_outcome = 'pending')
        OR (acquisition_outcome = 'succeeded' AND publication_outcome IN ('accepted', 'rejected'))
        OR (acquisition_outcome IN ('failed', 'skipped') AND publication_outcome = 'skipped')),
    CHECK (publication_outcome <> 'accepted' OR (observation_count > 0 AND source_url IS NOT NULL))
);

CREATE INDEX refresh_statement_revision
    ON financial.refresh_statement (revision_id) WHERE revision_id IS NOT NULL;

CREATE TABLE financial.source_observation (
    observation_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    revision_id bigint NOT NULL REFERENCES financial.statement_revision,
    table_index integer NOT NULL CHECK (table_index >= 0),
    row_index integer NOT NULL CHECK (row_index >= 0),
    period_end date NOT NULL CHECK (isfinite(period_end)),
    source_label text NOT NULL,
    raw_value text,
    parsed_amount numeric,
    value_status text NOT NULL CHECK (value_status IN ('parsed', 'missing', 'unparseable')),
    value_kind text CHECK (value_kind IN ('number', 'percentage')),
    UNIQUE (revision_id, period_end, table_index, row_index),
    CHECK ((value_status = 'parsed' AND parsed_amount IS NOT NULL AND value_kind IS NOT NULL)
        OR (value_status IN ('missing', 'unparseable') AND parsed_amount IS NULL AND value_kind IS NULL)),
    CHECK (parsed_amount NOT IN ('NaN'::numeric, 'Infinity'::numeric, '-Infinity'::numeric))
);

CREATE TABLE financial.company_statement_state (
    company_id bigint NOT NULL,
    provider text NOT NULL,
    frequency text NOT NULL,
    statement_type text NOT NULL,
    accepted_run_id uuid NOT NULL,
    PRIMARY KEY (company_id, provider, frequency, statement_type),
    FOREIGN KEY (company_id, provider, frequency, statement_type, accepted_run_id)
        REFERENCES financial.refresh_statement (company_id, provider, frequency, statement_type, run_id)
);

GRANT USAGE ON SCHEMA financial TO egx_web_dev_writer;
GRANT SELECT, INSERT ON financial.company, financial.refresh_run, financial.refresh_statement,
    financial.statement_revision, financial.source_observation, financial.company_statement_state
    TO egx_web_dev_writer;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA financial TO egx_web_dev_writer;
GRANT UPDATE (status, completed_at, retrieved_at, error_code, error_message)
    ON financial.refresh_run TO egx_web_dev_writer;
GRANT UPDATE (acquisition_outcome, publication_outcome, revision_id, observation_count,
    source_url, quality_summary, error_code, error_message, retryable, http_status)
    ON financial.refresh_statement TO egx_web_dev_writer;
GRANT UPDATE (accepted_run_id) ON financial.company_statement_state TO egx_web_dev_writer;
