CREATE TABLE chunk_embeddings (
    chunk_id uuid NOT NULL REFERENCES document_chunks (id) ON DELETE CASCADE,
    model_id text NOT NULL CHECK (char_length(btrim(model_id)) > 0),
    embedding vector(384) NOT NULL CHECK (vector_norm(embedding) > 0),
    PRIMARY KEY (chunk_id, model_id)
);
