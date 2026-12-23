"""Django's template engine, with the drawing of each page timed as the step "template"."""

from django.template.backends.django import DjangoTemplates

from .timing import timed


class TimedTemplates(DjangoTemplates):
    def get_template(self, template_name):
        # A new wrapper every time, so marking it changes no other page's
        template = super().get_template(template_name)
        template.render = timed("template")(template.render)
        return template
