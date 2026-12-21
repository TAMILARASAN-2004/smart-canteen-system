import os, time, mysql.connector
from werkzeug.security import generate_password_hash
import config

for attempt in range(30):
    try:
        db = mysql.connector.connect(host=config.MYSQL_HOST, user=config.MYSQL_USER,
                                     password=config.MYSQL_PASSWORD)
        break
    except mysql.connector.Error:
        if attempt == 29:
            raise
        time.sleep(3)

cur = db.cursor()
schema = open("canteen.sql").read().replace("college_canteen", config.MYSQL_DATABASE)
for statement in schema.split(";"):
    if statement.strip():
        cur.execute(statement)
email = os.environ["ADMIN_EMAIL"].lower()
cur.execute("SELECT id FROM admins WHERE email=%s", (email,))
if not cur.fetchone():
    cur.execute("INSERT INTO admins (email,password) VALUES (%s,%s)",
                (email, generate_password_hash(os.environ["ADMIN_PASSWORD"])))
db.commit()
