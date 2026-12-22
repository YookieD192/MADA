CREATE TABLE projects (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 200),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE documents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    project_id uuid NOT NULL REFERENCES projects (id) ON DELETE CASCADE,
    initial_sha256 text NOT NULL CHECK (initial_sha256 ~ '^[0-9a-f]{64}$'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, initial_sha256)
);

CREATE INDEX documents_project_created_idx ON documents (project_id, created_at, id);

CREATE TABLE document_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id uuid NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    version_number integer NOT NULL CHECK (version_number > 0),
    original_filename text NOT NULL CHECK (char_length(original_filename) BETWEEN 1 AND 255),
    format text NOT NULL CHECK (format IN ('pdf', 'docx', 'txt', 'md')),
    size_bytes bigint NOT NULL CHECK (size_bytes > 0),
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    storage_key text NOT NULL UNIQUE CHECK (storage_key ~ '^[0-9a-f]{32}$'),
    extracted_text text NOT NULL CHECK (char_length(extracted_text) > 0),
    chunk_count integer NOT NULL CHECK (chunk_count > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (document_id, version_number),
    UNIQUE (document_id, sha256)
);

CREATE TABLE document_chunks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    version_id uuid NOT NULL REFERENCES document_versions (id) ON DELETE CASCADE,
    chunk_number integer NOT NULL CHECK (chunk_number > 0),
    content text NOT NULL CHECK (char_length(content) > 0),
    source_locator jsonb NOT NULL CHECK (jsonb_typeof(source_locator) = 'object'),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (version_id, chunk_number)
);

CREATE FUNCTION reject_document_version_update() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Document versions are immutable';
END;
$$;

CREATE TRIGGER document_versions_immutable
    BEFORE UPDATE ON document_versions
    FOR EACH ROW EXECUTE FUNCTION reject_document_version_update();
