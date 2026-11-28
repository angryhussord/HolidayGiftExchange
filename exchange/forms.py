from django import forms
from django.contrib.auth.forms import UserCreationForm

from .models import ExchangeYear, Member, Relationship, Rule, WishList


class JoinForm(UserCreationForm):
    pass


class MemberForm(forms.ModelForm):
    class Meta:
        model = Member
        fields = ["name"]


class WishListForm(forms.ModelForm):
    class Meta:
        model = WishList
        fields = ["label", "url"]
        widgets = {"url": forms.URLInput(attrs={"placeholder": "https://..."})}


class FamilyScopedForm(forms.ModelForm):
    def __init__(self, *args, family, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.family = family
        for name in ("source", "target", "giver", "recipient"):
            if name in self.fields:
                self.fields[name].queryset = Member.objects.filter(family=family)


class RelationshipForm(FamilyScopedForm):
    class Meta:
        model = Relationship
        fields = ["source", "kind", "target"]


class RuleForm(FamilyScopedForm):
    class Meta:
        model = Rule
        fields = ["kind", "giver", "recipient"]


class YearForm(FamilyScopedForm):
    class Meta:
        model = ExchangeYear
        fields = ["year", "avoid_previous_years"]
        help_texts = {
            "avoid_previous_years": (
                "Exclude recipients from this many previous calendar years. "
                "0 allows repeats; 1 avoids last year's recipients."
            )
        }


class LookbackForm(forms.ModelForm):
    class Meta:
        model = ExchangeYear
        fields = ["avoid_previous_years"]
