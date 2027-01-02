from django.urls import path

from . import manage_views
from .views import (
    channel_create, dashboard_home, listing_create, page_create, product_create,
    storefront_manager, orders_manage, order_fulfill, orders_bulk_action,
    channel_sync, listing_sync,
    resend_order_confirmation, resend_fulfillment_email,
)

app_name = 'dashboard'

urlpatterns = [
    path('', dashboard_home, name='home'),
    path('manage/', storefront_manager, name='manage'),
    path('manage/products/', manage_views.products, name='products'),
    path('manage/products/<int:pk>/', manage_views.product_edit, name='product_edit'),
    path('manage/pages/', manage_views.pages, name='pages'),
    path('manage/pages/<int:pk>/', manage_views.page_edit, name='page_edit'),
    path('manage/settings/', manage_views.store_settings, name='store_settings'),
    path('manage/discounts/', manage_views.discounts, name='discounts'),
    path('manage/discounts/coupons/new/', manage_views.coupon_edit, name='coupon_create'),
    path('manage/discounts/coupons/<int:pk>/', manage_views.coupon_edit, name='coupon_edit'),
    path('manage/discounts/sales/new/', manage_views.sale_edit, name='sale_create'),
    path('manage/discounts/sales/<int:pk>/', manage_views.sale_edit, name='sale_edit'),
    path('manage/toggle/<str:kind>/<int:pk>/', manage_views.toggle, name='toggle'),
    path('manage/products/new/', product_create, name='product_create'),
    path('manage/pages/new/', page_create, name='page_create'),
    path('manage/channels/new/', channel_create, name='channel_create'),
    path('manage/channels/<int:channel_id>/sync/', channel_sync, name='channel_sync'),
    path('manage/listings/new/', listing_create, name='listing_create'),
    path('manage/listings/<int:listing_id>/sync/', listing_sync, name='listing_sync'),
    path('manage/orders/', orders_manage, name='orders_manage'),
    path('manage/orders/<str:order_number>/', order_fulfill, name='order_fulfill'),
    path('manage/orders/<str:order_number>/resend-confirmation/', resend_order_confirmation, name='resend_order_confirmation'),
    path('manage/orders/updates/<int:update_id>/resend-email/', resend_fulfillment_email, name='resend_fulfillment_email'),
    path('manage/orders/bulk/action/', orders_bulk_action, name='orders_bulk_action'),
]
