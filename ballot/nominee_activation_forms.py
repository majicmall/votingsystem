from django import forms


class NomineeActivationForm(forms.Form):
    nominee_name = forms.CharField(
        label="Your Official Nominee Name",
        max_length=255,
        strip=True,
        widget=forms.TextInput(attrs={
            "placeholder": "Enter your name exactly as listed on the ballot",
            "autocomplete": "name",
        }),
    )

    email = forms.EmailField(
        label="Your Email Address",
        max_length=254,
        widget=forms.EmailInput(attrs={
            "placeholder": "Enter your email address",
            "autocomplete": "email",
        }),
    )

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()
