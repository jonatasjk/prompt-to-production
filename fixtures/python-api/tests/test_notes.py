def test_create_and_list(client):
    status, note = client.request("POST", "/notes", {"text": "Buy milk"})
    assert status == 201
    assert client.request("GET", "/notes") == (200, [note])


def test_text_is_required(client):
    assert client.request("POST", "/notes", {"text": " "})[0] == 400


def test_unknown_path(client):
    assert client.request("GET", "/nothing")[0] == 404
