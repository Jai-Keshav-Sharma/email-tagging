from pymongo.asynchronous.mongo_client import AsyncMongoClient

from app.settings import settings

client = AsyncMongoClient(
    settings.mongodb_uri,
    serverSelectionTimeoutMS=5000,
    appname="email-tagging",
)
database = client[settings.mongodb_db]

prompts = database[settings.mongodb_prompts_collection]
tenants = database[settings.mongodb_tenants_collection]
graphs = database[settings.mongodb_graphs_collection]
runs = database[settings.mongodb_runs_collection]


async def ensure_indexes() -> None:
    await prompts.create_index(
        [("namespace", 1), ("type", 1), ("node", 1), ("provider", 1), ("version", 1)],
        unique=True,
    )
    await tenants.create_index("namespace", unique=True)
    await graphs.create_index([("namespace", 1), ("version", 1)], unique=True)
    await runs.create_index("run_id", unique=True)
    await runs.create_index([("namespace", 1), ("created_at", -1)])
    await runs.create_index([("namespace", 1), ("message_id", 1)])


async def save_run(run: dict) -> None:
    await runs.insert_one(run)


async def close() -> None:
    await client.close()