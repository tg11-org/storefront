"""Dashboard pages for editing products, store pages, store settings and discounts."""
from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import user_passes_test
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from catalog.models import Product, ProductImage, StorePage, StoreSettings
from pricing.models import Coupon, Promotion

from .manage_forms import (
    MAX_IMAGES, CouponForm, ImageFormSet, PageEditForm, ProductEditForm, SaleForm, StoreSettingsForm, VariantFormSet,
)
from .views import _is_superuser

superuser_required = user_passes_test(_is_superuser)


@superuser_required
def products(request):
    queryset = Product.objects.prefetch_related('variants', 'images')
    search = request.GET.get('search', '').strip()
    show = request.GET.get('show', '')
    if search:
        queryset = queryset.filter(Q(name__icontains=search) | Q(slug__icontains=search) | Q(variants__sku__icontains=search)).distinct()
    if show in ('active', 'hidden'):
        queryset = queryset.filter(is_active=show == 'active')
    elif show == 'featured':
        queryset = queryset.filter(is_featured=True)
    page = Paginator(queryset, 24).get_page(request.GET.get('page'))
    rows = []
    for product in page:
        sizes = [variant for variant in product.variants.all() if variant.is_active]
        prices = [variant.price for variant in sizes]
        rows.append({
            'product': product,
            'image': next(iter(product.images.all()), None),
            'sizes': len(sizes),
            'low': min(prices, default=None),
            'high': max(prices, default=None),
            'sold_out': [variant.display_size_label for variant in sizes if not variant.stock_quantity],
        })
    return render(request, 'dashboard/products.html', {'rows': rows, 'page': page, 'search': search, 'show': show})


@superuser_required
def product_edit(request, pk):
    product = get_object_or_404(Product, pk=pk)
    data, files = (request.POST, request.FILES) if request.method == 'POST' else (None, None)
    form = ProductEditForm(data, files, instance=product)
    variants = VariantFormSet(data, instance=product, prefix='sizes')
    images = ImageFormSet(data, instance=product, prefix='images')
    saved_product = Product.objects.get(pk=pk)
    default_id = product.variants.filter(is_default=True).values_list('pk', flat=True).first()

    if request.method == 'POST':
        default_id = request.POST.get('default_size') or default_id
        # Run every check, so all the mistakes show at once.
        if all([form.is_valid(), variants.is_valid(), images.is_valid()]):
            new_images = form.cleaned_data['new_images']
            kept = product.images.count() - len(images.deleted_forms)
            if kept + len(new_images) > MAX_IMAGES:
                form.add_error('new_images', f'That would make {kept + len(new_images)} pictures. The most is {MAX_IMAGES}.')
            else:
                raised = _save_product(form, variants, images, new_images, default_id)
                messages.success(request, f'{product.name} was saved.')
                if raised:
                    messages.warning(request, f'Raised to the lowest price allowed for the supplier cost: {", ".join(raised)}.')
                return redirect('dashboard:product_edit', pk=product.pk)

    return render(request, 'dashboard/product_edit.html', {
        'product': saved_product, 'form': form, 'variants': variants, 'images': images, 'default_id': str(default_id or ''),
    })


@transaction.atomic
def _save_product(form, variants, images, new_images, default_id):
    """Save everything on the product page. Returns the sizes whose price the shop raised."""
    product = form.save()
    raised = []
    for variant in variants.save(commit=False):
        asked = variant.price
        variant.save()
        if variant.price != asked:
            raised.append(f'{variant.display_size_label} ${variant.price}')

    default = product.variants.filter(pk=default_id).first() if str(default_id or '').isdigit() else None
    default = default or product.variants.filter(is_default=True).first() or product.variants.first()
    if default and not default.is_default:
        product.variants.filter(is_default=True).update(is_default=False)
        product.variants.filter(pk=default.pk).update(is_default=True)

    images.save()
    last = product.images.order_by('-sort_order').values_list('sort_order', flat=True).first()
    for offset, image in enumerate(new_images, start=0 if last is None else last + 1):
        ProductImage.objects.create(product=product, image=image, alt_text=product.name, sort_order=offset)
    return raised


@superuser_required
def pages(request):
    return render(request, 'dashboard/pages.html', {'pages': StorePage.objects.prefetch_related('products')})


@superuser_required
def page_edit(request, pk):
    page = get_object_or_404(StorePage, pk=pk)
    form = PageEditForm(request.POST or None, request.FILES or None, instance=page)
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, f'{page.title} was saved.')
        return redirect('dashboard:page_edit', pk=page.pk)
    return render(request, 'dashboard/page_edit.html', {'form': form, 'page': StorePage.objects.get(pk=pk)})


@superuser_required
def store_settings(request):
    form = StoreSettingsForm(request.POST or None, request.FILES or None, instance=StoreSettings.current())
    if request.method == 'POST' and form.is_valid():
        form.save()
        messages.success(request, 'Store settings were saved.')
        return redirect('dashboard:store_settings')
    return render(request, 'dashboard/store_settings.html', {'form': form})


def _discount_state(item, used_up=False):
    """Badge text and style for a coupon or a sale."""
    now = timezone.now()
    if not item.active:
        return 'Off', 'off'
    if item.ends_at and item.ends_at < now:
        return 'Ended', 'off'
    if item.starts_at and item.starts_at > now:
        return 'Scheduled', 'waiting'
    if used_up:
        return 'Used up', 'off'
    return 'On', 'paid'


def _discount_text(promotion):
    kinds = Promotion.PromotionType
    if promotion.promotion_type == kinds.PERCENT_OFF:
        return f'{promotion.value.normalize():f}% off'
    if promotion.promotion_type == kinds.FIXED_OFF:
        return f'${promotion.value} off'
    return promotion.get_promotion_type_display()


@superuser_required
def discounts(request):
    coupons = [
        {
            'item': coupon,
            'state': _discount_state(coupon, coupon.max_total_uses is not None and coupon.usage_count >= coupon.max_total_uses),
            'text': ' + '.join(_discount_text(promotion) for promotion in coupon.promotions.all()) or 'No discount set',
        }
        for coupon in Coupon.objects.prefetch_related('promotions')
    ]
    sales = [
        {'item': sale, 'state': _discount_state(sale, sale.max_uses is not None and sale.usage_count >= sale.max_uses), 'text': _discount_text(sale)}
        for sale in Promotion.objects.filter(coupons__isnull=True)
    ]
    return render(request, 'dashboard/discounts.html', {'coupons': coupons, 'sales': sales})


def _discount_form(request, form, *, title, new, noun):
    if request.method == 'POST' and form.is_valid():
        with transaction.atomic():
            item = form.save_for(request.user)
        messages.success(request, f'{item} was saved.')
        return redirect('dashboard:discounts')
    return render(request, 'dashboard/discount_form.html', {
        'form': form, 'title': title, 'new': new, 'noun': noun, 'zone': timezone.get_current_timezone_name(),
    })


@superuser_required
def coupon_edit(request, pk=None):
    coupon = get_object_or_404(Coupon, pk=pk) if pk else None
    return _discount_form(
        request, CouponForm(request.POST or None, instance=coupon),
        title=coupon.code if coupon else 'Add coupon', new=coupon is None, noun='coupon',
    )


@superuser_required
def sale_edit(request, pk=None):
    sale = get_object_or_404(Promotion, pk=pk, coupons__isnull=True) if pk else None
    return _discount_form(
        request, SaleForm(request.POST or None, instance=sale),
        title=sale.name if sale else 'Add sale', new=sale is None, noun='sale',
    )


# What the on/off buttons in the lists change: model, field, words for on and off, list to return to.
TOGGLES = {
    'product': (Product, 'is_active', 'now shows in the shop', 'is now hidden', 'dashboard:products'),
    'page': (StorePage, 'is_published', 'now shows in the shop', 'is now hidden', 'dashboard:pages'),
    'coupon': (Coupon, 'active', 'is on', 'is off', 'dashboard:discounts'),
    'sale': (Promotion, 'active', 'is on', 'is off', 'dashboard:discounts'),
}


@superuser_required
@require_POST
def toggle(request, kind, pk):
    if kind not in TOGGLES:
        raise Http404
    model, field, on_text, off_text, back = TOGGLES[kind]
    item = get_object_or_404(model, pk=pk)
    # The button says which state it asks for, so a double tap does not undo itself.
    turn_on = request.POST.get('state') == 'on'
    setattr(item, field, turn_on)
    item.save(update_fields=[field, 'updated_at'])
    messages.success(request, f'{item} {on_text if turn_on else off_text}.')
    return redirect(back)
