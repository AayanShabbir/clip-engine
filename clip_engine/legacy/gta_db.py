import hashlib, os, sqlite3, time


def connect(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE IF NOT EXISTS jobs ("
                "id TEXT PRIMARY KEY, src TEXT, status TEXT, error TEXT,"
                "created_at REAL, updated_at REAL)")
    con.execute("CREATE TABLE IF NOT EXISTS clips ("
                "id INTEGER PRIMARY KEY, job_id TEXT, start REAL, end REAL,"
                "score REAL, hook TEXT, path TEXT, status TEXT, created_at REAL)")
    try:
        con.execute("ALTER TABLE clips ADD COLUMN discord_message_id TEXT")
    except sqlite3.OperationalError:
        pass
    con.commit()
    return con


def job_id(src):
    st = os.stat(src)
    return hashlib.sha1(f"{src}{st.st_size}{st.st_mtime}".encode()).hexdigest()


def add_job(con, src):
    jid = job_id(src)
    con.execute("INSERT OR IGNORE INTO jobs (id,src,status,created_at,updated_at)"
                " VALUES (?,?,?,?,?)", (jid, src, "new", time.time(), time.time()))
    con.commit()
    return jid


def next_new(con):
    row = con.execute("SELECT id FROM jobs WHERE status='new' ORDER BY created_at LIMIT 1").fetchone()
    return row[0] if row else None
