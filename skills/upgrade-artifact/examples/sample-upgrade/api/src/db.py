import os
import psycopg2
from psycopg2 import pool

POOL = pool.ThreadedConnectionPool(2, 20, os.environ["DATABASE_URL"])
