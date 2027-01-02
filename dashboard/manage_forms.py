"""Forms for editing products, pages, store settings and discounts from the dashboard."""
from __future__ import annotations

from decimal import Decimal

from django import forms
from django.core.exceptions import ValidationError

from catalog.models import Product, ProductImage, ProductVariant, StorePage, StoreSettings
from pricing.models import Coupon, Promotion, PromotionScope

MAX_IMAGES = 10


def _datetime_input():
    return forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M')


class MultipleImageInput(forms.FileInput):
    allow_multiple_selected = True


class MultipleImageField(forms.ImageField):
    widget = MultipleImageInput

    def clean(self, data, initial=None):
        files = data if isinstance(data, (list, tuple)) else [data]
        return [super(MultipleImageField, self).clean(item, initial) for item in files if item]


class ProductEditForm(forms.ModelForm):
    new_images = MultipleImageField(
        required=False,
        label='Add pictures',
        help_text=f'You can pick several at once. A product can have up to {MAX_IMAGES}.',
    )

    class Meta:
        model = Product
        fields = (
            'name', 'slug', 'short_description', 'description', 'product_type', 'default_source',
            'allow_custom_requests', 'custom_request_label', 'custom_request_help_text',
            'is_active', 'is_featured',
        )
        widgets = {'description': forms.Textarea(attrs={'rows': 8})}
        labels = {
            'slug': 'Web address name',
            'default_source': 'Made by',
            'is_active': 'Show in the shop',
            'is_featured': 'Feature on the home page',
        }
        help_texts = {'slug': 'The last part of the product link. Changing it breaks links people already have.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['new_images'].widget.attrs['accept'] = 'image/*'


class VariantForm(forms.ModelForm):
    class Meta:
        model = ProductVariant
        fields = (
            'title', 'size_label', 'sku', 'price', 'compare_at_price', 'stock_quantity', 'max_order_quantity', 'is_active',
            'sort_order', 'weight_oz', 'length_in', 'width_in', 'height_in',
            'chest_width_in', 'body_length_in', 'sleeve_length_in', 'origin_country', 'hs_code', 'supplier_price',
        )
        labels = {
            'title': 'Name',
            'size_label': 'Size shown to shoppers',
            'sku': 'SKU',
            'compare_at_price': 'Compare at price',
            'stock_quantity': 'Stock',
            'max_order_quantity': 'Most per order',
            'is_active': 'Available',
            'weight_oz': 'Weight (oz)',
            'length_in': 'Length (in)',
            'width_in': 'Width (in)',
            'height_in': 'Height (in)',
            'chest_width_in': 'Chest (in)',
            'body_length_in': 'Body length (in)',
            'sleeve_length_in': 'Sleeve (in)',
            'hs_code': 'HS code',
            'supplier_price': 'Supplier price',
        }
        help_texts = {'max_order_quantity': ''}

    MAIN_FIELDS = ('title', 'sku', 'price', 'compare_at_price', 'stock_quantity', 'max_order_quantity', 'is_active')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.instance.pk:
            self.initial['title'] = ''

    def main_fields(self):
        return [self[name] for name in self.MAIN_FIELDS]

    def more_fields(self):
        return [self[name] for name in self.Meta.fields if name not in self.MAIN_FIELDS]

    def more_has_errors(self):
        return any(field.errors for field in self.more_fields())


VariantFormSet = forms.inlineformset_factory(Product, ProductVariant, form=VariantForm, extra=1, can_delete=False)


class ImageForm(forms.ModelForm):
    class Meta:
        model = ProductImage
        fields = ('alt_text', 'sort_order')
        labels = {'alt_text': 'Description', 'sort_order': 'Order'}


ImageFormSet = forms.inlineformset_factory(Product, ProductImage, form=ImageForm, extra=0, can_delete=True)


class RemovableImageMixin:
    """Adds a "remove the current picture" tick box for one optional image field."""

    image_field = ''

    def _setup_image(self, label):
        self.fields[self.image_field].widget = forms.FileInput(attrs={'accept': 'image/*'})
        if self.instance.pk and getattr(self.instance, self.image_field):
            self.fields['remove_image'] = forms.BooleanField(required=False, label=label)

    def save(self, commit=True):
        # A newly chosen picture wins over the tick box.
        if self.cleaned_data.get('remove_image') and self.image_field not in self.changed_data:
            setattr(self.instance, self.image_field, '')
        return super().save(commit)


class PageEditForm(RemovableImageMixin, forms.ModelForm):
    image_field = 'hero_image'

    class Meta:
        model = StorePage
        fields = ('title', 'slug', 'summary', 'body', 'hero_image', 'products', 'is_published', 'sort_order')
        widgets = {
            'body': forms.Textarea(attrs={'rows': 12}),
            'products': forms.CheckboxSelectMultiple,
        }
        labels = {
            'slug': 'Web address name',
            'hero_image': 'Top picture',
            'products': 'Products on this page',
            'is_published': 'Show in the shop',
            'sort_order': 'Order in the list',
        }
        help_texts = {'slug': 'The last part of the page link. Changing it breaks links people already have.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._setup_image('Remove the top picture')


class StoreSettingsForm(RemovableImageMixin, forms.ModelForm):
    image_field = 'social_image'

    class Meta:
        model = StoreSettings
        fields = ('name', 'support_email', 'tagline', 'motd', 'footer_text', 'free_shipping_threshold', 'order_prefix', 'social_image')
        labels = {
            'name': 'Shop name',
            'tagline': 'Home page headline',
            'motd': 'Banner message',
            'footer_text': 'Footer text',
            'free_shipping_threshold': 'Free shipping from ($)',
            'order_prefix': 'Order number prefix',
            'social_image': 'Link preview picture',
        }
        help_texts = {
            'motd': 'Shown at the top of every page. It is only text, so changing it does not change a discount.',
            'free_shipping_threshold': 'Order total after discounts. Use 0 to turn free shipping off.',
            'order_prefix': 'Only used for new orders.',
            'social_image': 'Used when a shop link is shared and the page has no picture of its own.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._setup_image('Remove the link preview picture')

    def clean_free_shipping_threshold(self):
        value = self.cleaned_data['free_shipping_threshold']
        if value < 0:
            raise ValidationError('Use 0 or more.')
        return value

    def clean_order_prefix(self):
        # The order number is part of the order page's address.
        value = self.cleaned_data['order_prefix'].strip()
        if not value.replace('-', '').isalnum() or not value.isascii():
            raise ValidationError('Use only letters, numbers and dashes.')
        return value


DISCOUNT_TYPES = [
    (Promotion.PromotionType.PERCENT_OFF, 'Percent off'),
    (Promotion.PromotionType.FIXED_OFF, 'Dollars off'),
    (Promotion.PromotionType.FREE_SHIPPING, 'Free shipping'),
]


def validate_discount(form, cleaned):
    kind, value = cleaned.get('promotion_type'), cleaned.get('value')
    if kind == Promotion.PromotionType.FREE_SHIPPING:
        cleaned['value'] = Decimal('0.00')
    elif kind and 'value' not in form.errors:
        if value is None or value <= 0:
            form.add_error('value', 'Enter an amount above 0.')
        elif kind == Promotion.PromotionType.PERCENT_OFF and value > 100:
            form.add_error('value', 'A percentage cannot be above 100.')


def validate_dates(form, cleaned):
    start, end = cleaned.get('starts_at'), cleaned.get('ends_at')
    if start and end and end <= start:
        form.add_error('ends_at', 'The end must be after the start.')


class CouponForm(forms.ModelForm):
    """A code and its discount, edited together.

    The discount lives on a Promotion. It can only be edited here when this coupon is
    the promotion's only one; anything more involved is left to the full admin.
    """

    promotion_type = forms.ChoiceField(label='Discount', choices=DISCOUNT_TYPES)
    value = forms.DecimalField(label='Amount', required=False, max_digits=10, decimal_places=2, min_value=0, help_text='Percent or dollars. Not used for free shipping.')

    class Meta:
        model = Coupon
        fields = (
            'code', 'min_subtotal', 'max_total_uses', 'max_uses_per_customer', 'first_order_only',
            'starts_at', 'ends_at', 'active',
        )
        widgets = {'starts_at': _datetime_input(), 'ends_at': _datetime_input()}
        labels = {
            'min_subtotal': 'Smallest order ($)',
            'max_total_uses': 'Total uses allowed',
            'max_uses_per_customer': 'Uses per customer',
            'first_order_only': 'First order only',
            'starts_at': 'Starts',
            'ends_at': 'Ends',
            'active': 'Turned on',
        }
        help_texts = {
            'code': 'What shoppers type in. Capital letters do not matter.',
            'max_total_uses': 'Leave blank for no limit.',
            'max_uses_per_customer': 'Leave blank for no limit. Needs a signed-in customer.',
            'first_order_only': 'Only checked for signed-in customers.',
            'starts_at': 'Leave blank to start now.',
            'ends_at': 'Leave blank for no end.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['code'].widget.attrs.update({'autocapitalize': 'characters', 'autocomplete': 'off'})
        promotions = list(self.instance.promotions.all()) if self.instance.pk else []
        self.promotion = promotions[0] if len(promotions) == 1 else None
        self.discount_locked = bool(promotions) and not (
            self.promotion
            and self.promotion.coupons.count() == 1
            and self.promotion.promotion_type in dict(DISCOUNT_TYPES)
        )
        if self.discount_locked:
            del self.fields['promotion_type'], self.fields['value']
        elif self.promotion:
            self.initial.setdefault('promotion_type', self.promotion.promotion_type)
            self.initial.setdefault('value', self.promotion.value)

    def clean_code(self):
        code = self.cleaned_data['code'].strip().upper()
        if not code:
            raise ValidationError('Enter a code.')
        if Coupon.objects.filter(code__iexact=code).exclude(pk=self.instance.pk).exists():
            raise ValidationError('That code already exists.')
        return code

    def clean(self):
        cleaned = super().clean()
        if not self.discount_locked:
            validate_discount(self, cleaned)
        validate_dates(self, cleaned)
        return cleaned

    def save_for(self, user):
        coupon = self.save(commit=False)
        coupon.created_by = coupon.created_by or user
        coupon.updated_by = user
        coupon.save()
        if not self.discount_locked:
            promotion = self.promotion or Promotion(name=f'Coupon {coupon.code}'[:160], created_by=user)
            promotion.promotion_type = self.cleaned_data['promotion_type']
            promotion.value = self.cleaned_data['value']
            promotion.updated_by = user
            promotion.save()
            coupon.promotions.add(promotion)
        return coupon


class SaleForm(forms.ModelForm):
    """A promotion without a code. It applies by itself."""

    EVERYTHING, PRODUCTS, PAGES = 'everything', 'products', 'pages'

    applies_to = forms.ChoiceField(
        label='Which carts get it',
        choices=[
            (EVERYTHING, 'Every cart'),
            (PRODUCTS, 'Carts with a chosen product'),
            (PAGES, 'Carts with a product from a chosen page'),
        ],
        help_text='The discount comes off the whole cart, not only the chosen products.',
    )
    products = forms.ModelMultipleChoiceField(Product.objects.all(), required=False, widget=forms.CheckboxSelectMultiple, label='Chosen products')
    pages = forms.ModelMultipleChoiceField(StorePage.objects.all(), required=False, widget=forms.CheckboxSelectMultiple, label='Chosen pages')

    class Meta:
        model = Promotion
        fields = ('name', 'promotion_type', 'value', 'min_subtotal', 'combinable', 'starts_at', 'ends_at', 'active')
        widgets = {'starts_at': _datetime_input(), 'ends_at': _datetime_input()}
        labels = {
            'promotion_type': 'Discount',
            'value': 'Amount',
            'min_subtotal': 'Smallest order ($)',
            'combinable': 'Can be added to another running sale',
            'starts_at': 'Starts',
            'ends_at': 'Ends',
            'active': 'Turned on',
        }
        help_texts = {
            'name': 'For you to recognize it.',
            'value': 'Percent or dollars. Not used for free shipping.',
            'starts_at': 'Leave blank to start now.',
            'ends_at': 'Leave blank for no end.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # A type this form does not offer would be saved as the first one in the list.
        self.discount_locked = bool(self.instance.pk) and self.instance.promotion_type not in dict(DISCOUNT_TYPES)
        if self.discount_locked:
            del self.fields['promotion_type'], self.fields['value']
        else:
            self.fields['promotion_type'].choices = DISCOUNT_TYPES
            self.fields['value'].required = False
        scopes = list(self.instance.scopes.all()) if self.instance.pk else []
        scope = scopes[0] if len(scopes) == 1 else None
        kinds = {
            PromotionScope.ScopeType.GLOBAL: self.EVERYTHING,
            PromotionScope.ScopeType.PRODUCTS: self.PRODUCTS,
            PromotionScope.ScopeType.PAGES: self.PAGES,
        }
        # Scopes this form cannot show (single SKUs, or several at once) are left alone.
        self.scope_locked = bool(scopes) and not (scope and scope.scope_type in kinds)
        if self.scope_locked:
            del self.fields['applies_to'], self.fields['products'], self.fields['pages']
        elif scope:
            self.initial.setdefault('applies_to', kinds[scope.scope_type])
            self.initial.setdefault('products', list(scope.products.values_list('pk', flat=True)))
            self.initial.setdefault('pages', list(scope.pages.values_list('pk', flat=True)))

    def clean(self):
        cleaned = super().clean()
        if not self.discount_locked:
            validate_discount(self, cleaned)
        validate_dates(self, cleaned)
        choice = cleaned.get('applies_to')
        if choice in (self.PRODUCTS, self.PAGES) and not cleaned.get(choice):
            self.add_error(choice, 'Choose at least one.')
        return cleaned

    def save_for(self, user):
        sale = self.save(commit=False)
        sale.created_by = sale.created_by or user
        sale.updated_by = user
        sale.save()
        if not self.scope_locked:
            choice = self.cleaned_data['applies_to']
            sale.scopes.all().delete()
            if choice == self.PRODUCTS:
                sale.scopes.create(scope_type=PromotionScope.ScopeType.PRODUCTS).products.set(self.cleaned_data['products'])
            elif choice == self.PAGES:
                sale.scopes.create(scope_type=PromotionScope.ScopeType.PAGES).pages.set(self.cleaned_data['pages'])
        return sale
