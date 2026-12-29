CREATE TABLE IF NOT EXISTS grading (
 id uuid PRIMARY KEY, owner_id uuid NOT NULL, idem text NOT NULL,
 script text NOT NULL, status text NOT NULL DEFAULT 'queued',
 outputs jsonb NOT NULL DEFAULT '{}', created timestamptz DEFAULT now(),
 UNIQUE(owner_id,idem)
);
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
