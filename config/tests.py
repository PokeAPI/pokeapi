from django.conf import settings
from django.test import SimpleTestCase


class OpenAPITests(SimpleTestCase):
    def test_documentation_links(self) -> None:
        docs_url = "https://pokeapi.co/v2/"
        schema = settings.SPECTACULAR_SETTINGS
        self.assertIn(f"[documentation]({docs_url})", schema["DESCRIPTION"])
        self.assertEqual(schema["EXTERNAL_DOCS"]["url"], docs_url)
