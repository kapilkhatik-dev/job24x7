import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager, closing
from importlib.util import find_spec
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from job24x7 import __version__
from job24x7.approval import encode, payload

if find_spec("mcp") is None:
    raise unittest.SkipTest("Install the mcp extra to test the stdio server.")

from anyio import fail_after
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


APP_URL = "https://jobs.ashbyhq.com/example/00000000-0000-4000-8000-000000000001"
TOOLS = {
    "initialize_profile": (False, False, True, False),
    "profile_status": (True, False, True, False),
    "save_candidate_profile": (False, True, False, False),
    "list_jobs": (True, False, True, False),
    "semantic_candidates": (True, False, True, False),
    "review_semantic_matches": (True, False, True, False),
    "show_job": (True, False, True, False),
    "fetch_jobs": (False, False, False, True),
    "verify_job": (False, True, False, False),
    "verify_greenhouse_job": (False, True, False, True),
    "prepare_application": (True, False, True, False),
    "dry_run_application": (True, False, True, False),
    "request_application_approval": (False, False, False, False),
    "reserve_application": (False, True, False, True),
    "record_submission": (False, True, True, True),
    "record_response": (False, True, False, True),
    "sync_tracker": (False, True, False, True),
}


class MCPServerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name) / "Candidate #1"
        self.reviewer = Ed25519PrivateKey.generate()
        self.database = self.home / "applications.sqlite3"
        self.workbook = self.home / "Applications.xlsx"

    @asynccontextmanager
    async def connect(self):
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-B", "-m", "job24x7.mcp_server"],
            env={
                "JOB24X7_HOME": str(self.home),
                "JOB24X7_REVIEWER_PUBLIC_KEY": encode(self.reviewer.public_key().public_bytes_raw()),
            },
        )
        with fail_after(25):
            async with stdio_client(parameters) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    yield session

    async def assert_catalog(self, session):
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        self.assertEqual(set(tools), set(TOOLS))
        keys = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
        for name, tool in tools.items():
            with self.subTest(tool=name):
                data = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
                self.assertTrue(data["description"])
                self.assertEqual(data["inputSchema"]["type"], "object")
                self.assertEqual(data["annotations"], dict(zip(keys, TOOLS[name])))

    async def call(self, session, name, **arguments):
        result = await session.call_tool(name, arguments)
        data = result.model_dump(mode="json", by_alias=True, exclude_none=True)
        self.assertFalse(data.get("isError"), data["content"])
        if "structuredContent" in data:
            return data["structuredContent"]
        return json.loads(data["content"][0]["text"])

    async def assert_tool_error(self, session, name, message, **arguments):
        result = await session.call_tool(name, arguments)
        data = result.model_dump(mode="json", by_alias=True, exclude_none=True)
        self.assertTrue(data["isError"])
        self.assertIn(message, data["content"][0]["text"])

    async def test_legacy_discovery_and_read_only_tools_on_fresh_profile(self):
        async with self.connect() as session:
            info = (await session.initialize()).model_dump(mode="json", by_alias=True)
            self.assertEqual(info["serverInfo"]["name"], "job24x7")
            self.assertIn("profile_status", info["instructions"])
            await self.assert_catalog(session)
            self.assertFalse((await self.call(session, "profile_status"))["initialized"])
            self.assertFalse(self.home.exists())
            initial = await self.call(session, "initialize_profile")
            tracker = self.workbook.read_bytes()
            self.assertEqual(await self.call(session, "initialize_profile"), initial)
            self.assertTrue((await self.call(session, "profile_status"))["initialized"])
            self.assertEqual((await self.call(session, "list_jobs", scope="all"))["result"], [])
            await self.assert_tool_error(session, "show_job", "Unknown job ID", job_id="missing")
            self.assertFalse(self.database.exists())
            self.assertEqual(self.workbook.read_bytes(), tracker)

    @unittest.skipUnless(hasattr(ClientSession, "discover"), "The 2026-07-28 protocol requires MCP SDK 2.x.")
    async def test_2026_07_28_discovery_and_call(self):
        async with self.connect() as session:
            info = (await session.discover()).model_dump(mode="json", by_alias=True)
            self.assertIn("2026-07-28", info["supportedVersions"])
            self.assertIn("profile_status", info["instructions"])
            self.assertEqual(info["_meta"]["io.modelcontextprotocol/serverInfo"]["version"], __version__)
            await self.assert_catalog(session)
            self.assertFalse((await self.call(session, "profile_status"))["initialized"])
            self.assertFalse(self.home.exists())

    async def test_preview_signed_reservation_and_receipt_over_stdio(self):
        async with self.connect() as session:
            await session.initialize()
            await self.call(session, "initialize_profile")
            email = "candidate@example.test"
            await self.call(session, "save_candidate_profile", patch={"contact": {"email": email}}, confirmed=True)
            job = await self.call(
                session, "verify_job", url=APP_URL, company="Example", title="Engineer", is_open=True,
                evidence="Synthetic open job.",
            )
            job_id = job["job_id"]
            with closing(sqlite3.connect(self.database, isolation_level=None)) as connection:
                # The oldest profile schema predates signed approval requests.
                connection.execute("DROP TABLE approvals")
            database = self.database.read_bytes()
            tracker = self.workbook.read_bytes()
            fields = [
                {"id": "email", "label": "Email", "type": "email", "required": True},
                {"id": "auth", "label": "Sponsorship", "type": "text", "required": True},
            ]
            preview = await self.call(session, "dry_run_application", job_id=job_id, fields=fields)
            prepared = await self.call(session, "prepare_application", job_id=job_id, fields=fields)
            self.assertFalse(preview["ready"])
            self.assertEqual(preview["answers_available"][0]["id"], "email")
            self.assertEqual(preview["blocked"][0]["id"], "auth")
            self.assertNotIn(email, json.dumps(preview))
            self.assertEqual(prepared["answers"][0]["value"], email)
            await self.assert_tool_error(
                session, "reserve_application", "unused approval request", approval_id="missing", approval_code="invalid",
            )
            self.assertEqual(self.database.read_bytes(), database)
            self.assertEqual(self.workbook.read_bytes(), tracker)

            approval = await self.call(session, "request_application_approval", job_id=job_id, form_url=APP_URL)
            reservation = {
                "approval_id": approval["approval_id"],
                "approval_code": encode(self.reviewer.sign(payload(approval))),
            }
            attempt = await self.call(session, "reserve_application", **reservation)
            await self.assert_tool_error(session, "reserve_application", "unused approval request", **reservation)
            receipt = {
                "job_id": job_id, "attempt_id": attempt["attempt_id"],
                "kind": "confirmation_page", "evidence": "Synthetic confirmation.",
            }
            first = await self.call(session, "record_submission", **receipt)
            self.assertEqual(first["sync"], {"synced": 1, "pending": 0})
            tracker = self.workbook.read_bytes()
            replay = await self.call(session, "record_submission", **receipt)
            self.assertTrue(replay["logged"])
            self.assertEqual(self.workbook.read_bytes(), tracker)
            self.assertEqual(await self.call(session, "sync_tracker"), {"synced": 0, "pending": 0})
            response = await self.call(
                session, "record_response", job_id=job_id, status="Interview", evidence="Synthetic invitation.",
            )
            self.assertEqual(response["sync"], {"synced": 1, "pending": 0})
