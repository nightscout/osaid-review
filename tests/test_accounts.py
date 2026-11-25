from django.core.management import call_command


def test_logout_requires_post(client, django_user_model, gateway):
    client.force_login(django_user_model.objects.create_user("someone"))
    assert client.get("/accounts/logout/").status_code == 405
    assert client.get("/").status_code == 200  # still signed in


def test_logout_post_signs_out(client, django_user_model, gateway):
    client.force_login(django_user_model.objects.create_user("someone"))
    response = client.post("/accounts/logout/")
    assert response.status_code == 302
    after = client.get("/")
    assert after.status_code == 302
    assert after["Location"] == "/accounts/login/?next=%2F"


def test_logout_needs_a_csrf_token(django_user_model, gateway):
    from django.test import Client

    client = Client(enforce_csrf_checks=True)
    client.force_login(django_user_model.objects.create_user("someone"))
    assert client.post("/accounts/logout/").status_code == 403


def test_the_pages_the_navigation_links_to_exist(client, django_user_model, gateway):
    client.force_login(django_user_model.objects.create_user("someone"))
    for path, heading in (
        ("/", "Pull requests"),
        ("/runs/", "Runs"),
        ("/strategies/", "Test strategies"),
    ):
        page = client.get(path).content.decode()
        assert f"<h1>{heading}</h1>" in page
        assert 'aria-current="page"' in page


def test_seed_demo_is_safe_to_run_twice(capsys):
    call_command("seed_demo")
    call_command("seed_demo")
    assert capsys.readouterr().out.count("Nothing to seed yet.") == 2


def test_logging_never_formats_a_request(settings):
    config = settings.LOGGING
    assert all("request" not in f["format"] for f in config["formatters"].values())
    assert not any("mail" in name for name in config["handlers"])
