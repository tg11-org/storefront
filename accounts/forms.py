from django import forms

from .models import Address


class AddressForm(forms.ModelForm):
    class Meta:
        model = Address
        fields = [
            'label',
            'address_type',
            'full_name',
            'company_name',
            'line1',
            'line2',
            'city',
            'state',
            'postal_code',
            'country',
            'phone_number',
            'is_default',
        ]
        labels = {
            'company_name': 'Company (optional)',
            'line1': 'Address',
            'line2': 'Apartment, suite, etc. (optional)',
            'state': 'State / Province / Region',
            'phone_number': 'Phone (optional)',
            'is_default': 'Make this my default address',
        }
        help_texts = {'country': 'Two-letter code, such as US or CA.'}
