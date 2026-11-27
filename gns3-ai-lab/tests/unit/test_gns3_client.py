import httpx
import pytest

from src.gns3 import GNS3Client, GNS3ConnectionError, GNS3Error, GNS3NodeStatus, GNS3NotFoundError

PROJECT = {"project_id": "p1", "name": "lab", "status": "opened"}
NODE = {
    "node_id": "n1",
    "project_id": "p1",
    "name": "R1",
    "status": "started",
    "node_type": "dynamips",
    "compute_id": "local",
    "console": 5000,
    "console_host": "0.0.0.0",
    "console_type": "telnet",
}


def make_client(handler):
    return GNS3Client("http://gns3.example:3080", transport=httpx.MockTransport(handler))


async def test_list_projects_and_compute_without_url():
    def handler(req):
        if req.url.path == "/v2/projects":
            return httpx.Response(200, json=[PROJECT])
        if req.url.path == "/v2/computes":  # real servers send host/port/protocol, no 'url'
            return httpx.Response(
                200,
                json=[
                    {
                        "compute_id": "local",
                        "name": "local",
                        "host": "127.0.0.1",
                        "port": 3080,
                        "protocol": "http",
                        "connected": True,
                    }
                ],
            )
        return httpx.Response(404)

    async with make_client(handler) as c:
        assert (await c.list_projects())[0].name == "lab"
        assert (await c.list_computes())[0].host == "127.0.0.1"


async def test_errors_are_typed():
    def handler(req):
        if req.url.path.endswith("missing"):
            return httpx.Response(404)
        return httpx.Response(409, text="conflict")

    async with make_client(handler) as c:
        with pytest.raises(GNS3NotFoundError):
            await c.get_project("missing")
        with pytest.raises(GNS3Error, match="409"):
            await c.get_project("p1")


async def test_connection_error_is_friendly():
    def handler(req):
        raise httpx.ConnectError("refused")

    async with make_client(handler) as c:
        with pytest.raises(GNS3ConnectionError, match="Is GNS3 running"):
            await c.list_projects()


async def test_console_endpoint_maps_wildcard_host():
    async with make_client(lambda r: httpx.Response(200, json=[NODE])) as c:
        node = (await c.list_nodes("p1"))[0]
        assert node.status == GNS3NodeStatus.STARTED
        assert c.console_endpoint(node) == ("gns3.example", 5000)
        assert c.console_endpoint(node, "10.1.1.1") == ("10.1.1.1", 5000)


async def test_create_node_from_template_renames():
    calls = []

    def handler(req):
        calls.append((req.method, req.url.path))
        if req.method == "POST":
            return httpx.Response(201, json={**NODE, "name": "IOSv-1"})
        return httpx.Response(200, json={**NODE, "name": "R1"})

    async with make_client(handler) as c:
        node = await c.create_node_from_template("p1", "tpl", x=1, y=2, name="R1")
    assert node.name == "R1"
    assert calls == [("POST", "/v2/projects/p1/templates/tpl"), ("PUT", "/v2/projects/p1/nodes/n1")]


async def test_no_console_raises():
    async with make_client(lambda r: httpx.Response(200, json=[{**NODE, "console": None}])) as c:
        node = (await c.list_nodes("p1"))[0]
        with pytest.raises(GNS3Error):
            c.console_endpoint(node)
