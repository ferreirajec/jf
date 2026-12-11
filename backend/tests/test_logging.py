async def test_request_id_is_generated(client):
    r = await client.get("/api/v1/health")
    assert len(r.headers["x-request-id"]) == 32


async def test_request_id_is_propagated(client):
    r = await client.get("/api/v1/health", headers={"X-Request-ID": "abc-123"})
    assert r.headers["x-request-id"] == "abc-123"
