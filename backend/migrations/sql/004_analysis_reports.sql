CREATE TABLE analysis_reports (
    id uuid PRIMARY KEY,
    version_id uuid NOT NULL REFERENCES document_versions (id) ON DELETE CASCADE,
    report jsonb NOT NULL CHECK (jsonb_typeof(report) = 'object')
);

CREATE INDEX analysis_reports_version_idx ON analysis_reports (version_id);
