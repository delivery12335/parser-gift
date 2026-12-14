from alembic import op

revision = "001"
down_revision = None

schema = """
CREATE TABLE users(uid INTEGER PRIMARY KEY);
CREATE TABLE user_settings(uid INTEGER PRIMARY KEY REFERENCES users,paused INTEGER DEFAULT 0,silent INTEGER DEFAULT 0,quiet TEXT,digest INTEGER DEFAULT 0,muted TEXT DEFAULT '[]');
CREATE TABLE collections(cid INTEGER PRIMARY KEY,title TEXT,total INTEGER,checked INTEGER);
CREATE TABLE scan_state(cid INTEGER PRIMARY KEY REFERENCES collections,baseline INTEGER DEFAULT 0,step INTEGER DEFAULT 0,due INTEGER DEFAULT 0,errors INTEGER DEFAULT 0);
CREATE TABLE system_settings(key TEXT PRIMARY KEY,value TEXT);
CREATE TABLE filters(fid INTEGER PRIMARY KEY AUTOINCREMENT,uid INTEGER REFERENCES users,enabled INTEGER DEFAULT 1,rule TEXT NOT NULL);
CREATE TABLE favorites(uid INTEGER REFERENCES users,cid INTEGER REFERENCES collections,PRIMARY KEY(uid,cid));
CREATE TABLE gifts(gid INTEGER PRIMARY KEY,cid INTEGER REFERENCES collections,slug TEXT,num INTEGER,model TEXT,background TEXT,symbol TEXT,rarity TEXT,media INTEGER,link TEXT);
CREATE TABLE listings(gid INTEGER REFERENCES gifts,currency TEXT,price INTEGER,previous INTEGER,first INTEGER,last INTEGER,changed INTEGER,status TEXT,version INTEGER,PRIMARY KEY(gid,currency));
CREATE TABLE price_history(gid INTEGER,currency TEXT,price INTEGER,at INTEGER,version INTEGER,PRIMARY KEY(gid,currency,version));
CREATE TABLE collection_snapshots(cid INTEGER,currency TEXT,at INTEGER,floor INTEGER,median TEXT,n INTEGER,PRIMARY KEY(cid,currency,at));
CREATE TABLE events(eid INTEGER PRIMARY KEY,source TEXT,gid INTEGER,currency TEXT,kind TEXT,version INTEGER,at INTEGER,UNIQUE(source,gid,currency,kind,version));
CREATE TABLE notifications(nid INTEGER PRIMARY KEY AUTOINCREMENT,uid INTEGER REFERENCES users,eid INTEGER REFERENCES events,body TEXT,fid INTEGER,status TEXT DEFAULT 'pending',attempts INTEGER DEFAULT 0,due INTEGER,UNIQUE(uid,eid));
CREATE INDEX by_owner ON filters(uid);
CREATE INDEX by_slug ON gifts(slug);
CREATE INDEX by_collection ON gifts(cid);
CREATE INDEX prices ON listings(currency,price);
CREATE INDEX active ON listings(status,last);
CREATE INDEX history_time ON price_history(at);
CREATE INDEX snapshot_time ON collection_snapshots(at);
CREATE INDEX event_time ON events(at);
CREATE INDEX pending ON notifications(status,due);
CREATE INDEX inbox ON notifications(uid,nid)
"""


def upgrade():
    for statement in schema.strip().split(";"):
        op.execute(statement.strip())


def downgrade():
    for name in [
        "notifications",
        "events",
        "collection_snapshots",
        "price_history",
        "listings",
        "gifts",
        "favorites",
        "filters",
        "system_settings",
        "scan_state",
        "collections",
        "user_settings",
        "users",
    ]:
        op.execute("DROP TABLE " + name)
