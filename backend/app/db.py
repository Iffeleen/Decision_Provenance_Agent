from pymongo import MongoClient
from flask import g, current_app


def get_db():
    """
    Return the MongoDB database for the current request context.
    A new connection is created on first call and reused for the
    rest of the request. Closed automatically by close_db().
    """
    if 'db' not in g:
        client = MongoClient(current_app.config['MONGO_URI'])
        g.db_client = client
        g.db = client[current_app.config['DB_NAME']]
    return g.db


def close_db(e=None):
    """
    Close the MongoDB client at the end of each request.
    Registered as a teardown function in create_app().
    """
    client = g.pop('db_client', None)
    if client is not None:
        client.close()
