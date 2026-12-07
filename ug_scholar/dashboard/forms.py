from django import forms

from api.models import Profile


class AuthorProfileForm(forms.ModelForm):
    class Meta:
        model = Profile
        fields = [
            "name",
            "scholar_id",
            "orcid",
            "source_author_id",
            "affiliation",
            "rank",
            "email",
            "college",
            "school",
            "department",
        ]


class AuthorEditForm(AuthorProfileForm):
    class Meta(AuthorProfileForm.Meta):
        fields = [
            "name", "scholar_id", "orcid", "affiliation", "rank", "email",
            "college", "school", "department",
        ]
        labels = {
            "scholar_id": "Google Scholar ID",
            "orcid": "ORCID",
            "school": "School / Institute / Center",
        }
        help_texts = {
            "scholar_id": "Enter the ID from the Google Scholar profile's user parameter."
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            field.widget.attrs["class"] = "form-control"

    def save(self):
        profile = super().save(commit=False)
        changed = set(self.changed_data)
        manual_fields = changed & Profile.PROVIDER_EDITABLE_FIELDS
        if manual_fields:
            profile.manual_metadata_fields = sorted(
                set(profile.manual_metadata_fields) | manual_fields
            )
            changed.add("manual_metadata_fields")
        if "scholar_id" in changed and profile.data_source == "google_scholar":
            # Let SerpAPI use the corrected Scholar ID on the next fetch.
            profile.source_author_id = None
            changed.add("source_author_id")
        profile.save(update_fields=changed)
        return profile
