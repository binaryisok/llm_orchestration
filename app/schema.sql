CREATE TABLE IF NOT EXISTS grading (
 id uuid PRIMARY KEY, owner_id uuid NOT NULL, idem text NOT NULL,
 script text NOT NULL, status text NOT NULL DEFAULT 'queued',
 outputs jsonb NOT NULL DEFAULT '{}', created timestamptz DEFAULT now(),
 UNIQUE(owner_id,idem)
);
ALTER TABLE grading ADD COLUMN IF NOT EXISTS model_tier text;
ALTER TABLE grading ADD COLUMN IF NOT EXISTS prompt_version text NOT NULL DEFAULT 'grading-v1';
CREATE INDEX IF NOT EXISTS grading_pending ON grading(created)
 WHERE status IN ('queued','running');
CREATE TABLE IF NOT EXISTS turns (
 owner_id uuid, conversation text, message text, digest text NOT NULL,
 terminal boolean NOT NULL DEFAULT false,
 PRIMARY KEY(owner_id,conversation,message)
);
CREATE TABLE IF NOT EXISTS events (
 id bigserial PRIMARY KEY, owner_id uuid NOT NULL, conversation text NOT NULL,
 message text NOT NULL, frame jsonb NOT NULL,
 FOREIGN KEY(owner_id,conversation,message) REFERENCES turns
);
CREATE INDEX IF NOT EXISTS playback ON events(owner_id,conversation,id);

-- Legacy replay rows had no timestamp. Start their window at migration.
ALTER TABLE events ADD COLUMN IF NOT EXISTS created_at timestamptz NOT NULL DEFAULT now();
CREATE INDEX IF NOT EXISTS expiring_events ON events(created_at)
 WHERE frame->>'type' IN ('transcript','audio');
CREATE INDEX IF NOT EXISTS grading_age ON grading(created);

-- Keep page data in the service database so deletion and audit commit together.
CREATE TABLE IF NOT EXISTS grading_pages (
 id bigserial PRIMARY KEY,
 job_id uuid REFERENCES grading(id) ON DELETE SET NULL,
 image bytea, ocr_text text,
 created_at timestamptz NOT NULL DEFAULT now(),
 CHECK (image IS NOT NULL OR ocr_text IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS grading_pages_age ON grading_pages(created_at);
CREATE TABLE IF NOT EXISTS retention_audit (
 ran_at timestamptz NOT NULL DEFAULT now(),
 transcripts bigint NOT NULL, tts_audio bigint NOT NULL,
 grading_scripts bigint NOT NULL, page_images bigint NOT NULL,
 ocr_text bigint NOT NULL, failures bigint NOT NULL
);
