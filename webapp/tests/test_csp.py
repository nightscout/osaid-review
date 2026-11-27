"""Every page has a Content-Security-Policy; the media proxy and reports keep their own."""

from osaid_review.csp import POLICY


def test_a_page_says_scripts_and_media_come_only_from_the_app(local_client):
    response = local_client.get("/pr/jwoglom/TandemKit/9004/")
    assert response.status_code == 200
    policy = response["Content-Security-Policy"]
    assert policy == POLICY
    for part in ("default-src 'self'", "img-src 'self'", "object-src 'none'", "base-uri 'none'"):
        assert part in policy


def test_the_sign_in_form_may_post_to_github_and_nowhere_else(local_client):
    policy = local_client.get("/").headers["Content-Security-Policy"]
    assert "form-action 'self' https://github.com" in policy


def test_a_response_with_its_own_policy_keeps_it(rf):
    from django.http import HttpResponse

    from osaid_review.csp import ContentSecurityPolicyMiddleware

    def view(request):
        response = HttpResponse("x")
        response["Content-Security-Policy"] = "default-src 'none'; sandbox"
        return response

    response = ContentSecurityPolicyMiddleware(view)(rf.get("/media/"))
    assert response["Content-Security-Policy"] == "default-src 'none'; sandbox"
