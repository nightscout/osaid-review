import pytest


@pytest.mark.django_db
def test_healthz_is_open_and_makes_no_query(client, django_assert_num_queries):
    with django_assert_num_queries(0):
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.content == b"ok"
    assert not response.cookies


@pytest.mark.django_db
def test_healthz_stays_open_in_local_mode(local_client, django_assert_num_queries):
    with django_assert_num_queries(0):
        response = local_client.get("/healthz")
    assert response.status_code == 200


def test_healthz_accepts_get_only(client):
    assert client.post("/healthz").status_code == 405


def test_gate_sends_everything_else_to_sign_in_without_a_session(client):
    for path in ("/", "/runs/", "/strategies/"):
        response = client.get(path)
        assert response.status_code == 302
        assert response["Location"].startswith("/accounts/login/?next=")
