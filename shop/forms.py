import re

from django import forms
from django.contrib.auth.forms import AuthenticationForm, SetPasswordForm, UserChangeForm, UserCreationForm
from django.contrib.auth.models import User
from django.db import transaction
from .accounts import resolve_login_name
from .models import SIZE_ORDER, Brand, BrandManager, Product, ProductVariant, UserProfile


class RegisterForm(UserCreationForm):
    email = forms.EmailField(label='E-mail', required=True)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ('username', 'email', 'password1', 'password2')
        labels = {'username': 'Логин'}

    def clean_email(self):
        email = self.cleaned_data['email'].lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError('Этот e-mail уже зарегистрирован.')
        return email

    def save(self, commit=True):
        user = super().save(commit=False)
        user.email = self.cleaned_data['email']
        if commit:
            user.save()
            profile, _created = UserProfile.objects.get_or_create(user=user)
            profile.email_verified_at = None
            profile.pending_email = ''
            profile.save(update_fields=['email_verified_at', 'pending_email'])
        return user


class BrandManagerRegisterForm(RegisterForm):
    class Meta(RegisterForm.Meta):
        fields = ('username', 'email', 'password1', 'password2')

    @transaction.atomic
    def save(self, commit=True):
        user = super().save(commit=commit)
        if commit:
            BrandManager.objects.create(user=user)
        return user


class StoreUserChangeForm(UserChangeForm):
    def clean_email(self):
        email = (self.cleaned_data.get('email') or '').strip().lower()
        if email and User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('Этот e-mail уже зарегистрирован.')
        return email


class EmailOrUsernameAuthenticationForm(AuthenticationForm):
    username = forms.CharField(
        label='Логин или почта',
        max_length=254,
        widget=forms.TextInput(attrs={'autofocus': True, 'autocomplete': 'username'}),
    )
    error_messages = {
        'invalid_login': 'Неверный логин или пароль. Попробуй ещё раз.',
        'inactive': 'Этот аккаунт отключён.',
    }

    def clean(self):
        username, error = resolve_login_name(self.cleaned_data.get('username'))
        if error:
            raise forms.ValidationError(error)
        self.cleaned_data['username'] = username
        return super().clean()


class BrandAuthenticationForm(EmailOrUsernameAuthenticationForm):
    def clean(self):
        data = super().clean()
        user = self.user_cache
        if user and not user.is_superuser and not BrandManager.objects.filter(user=user).exists():
            raise forms.ValidationError('Этот аккаунт не зарегистрирован как менеджер бренда.', code='not_brand_manager')
        return data


class PasswordResetRequestForm(forms.Form):
    email = forms.EmailField(label='Почта')

    def clean_email(self):
        return self.cleaned_data['email'].strip().lower()


class StoreSetPasswordForm(SetPasswordForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['new_password1'].label = 'Новый пароль'
        self.fields['new_password2'].label = 'Повторите пароль'


class EmailChangeForm(forms.Form):
    password = forms.CharField(label='Текущий пароль', widget=forms.PasswordInput)
    email = forms.EmailField(label='Новая почта')

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_password(self):
        password = self.cleaned_data['password']
        if not self.user.check_password(password):
            raise forms.ValidationError('Неверный пароль.')
        return password

    def clean_email(self):
        email = self.cleaned_data['email'].strip().lower()
        if email == (self.user.email or '').lower():
            raise forms.ValidationError('Это уже почта аккаунта.')
        if User.objects.filter(email__iexact=email).exclude(pk=self.user.pk).exists():
            raise forms.ValidationError('Этот e-mail уже зарегистрирован.')
        return email


def _any_carrier(cleaned):
    return any(cleaned.get(flag) for flag in ('offers_cdek', 'offers_yandex', 'offers_courier', 'offers_pickup'))


class BrandProfileForm(forms.ModelForm):
    class Meta:
        model = Brand
        fields = (
            'description', 'size_chart',
            'offers_cdek', 'offers_yandex', 'offers_courier', 'offers_pickup', 'pickup_address',
        )
        widgets = {
            'description': forms.Textarea(attrs={'rows': 5, 'placeholder': 'Коротко, своим голосом: кто вы и что шьёте'}),
            'size_chart': forms.Textarea(attrs={'rows': 6, 'placeholder': 'Каждая строка — размер. Например: M — грудь 96–100 см, длина 72 см'}),
            'pickup_address': forms.TextInput(attrs={'placeholder': 'Город, улица, как вас найти'}),
        }

    def clean(self):
        cleaned = super().clean()
        address = (cleaned.get('pickup_address') or '').strip()
        pickup = cleaned.get('offers_pickup')
        if not _any_carrier(cleaned):
            raise forms.ValidationError('Оставьте хотя бы один способ: СДЭК, Яндекс Доставку, курьера или самовывоз.')
        needs_address = pickup
        if self.instance.pk and self.instance.products.filter(offers_pickup=True, is_deleted=False).exists():
            needs_address = True
        if needs_address and not address:
            self.add_error('pickup_address', 'Напишите, где забирать вещь. Без адреса самовывоз в корзине не появится.')
        cleaned['pickup_address'] = address
        return cleaned


class BrandCreateForm(forms.ModelForm):
    class Meta:
        model = Brand
        fields = (
            'name', 'description',
            'offers_cdek', 'offers_yandex', 'offers_courier', 'offers_pickup', 'pickup_address',
        )
        widgets = {
            'name': forms.TextInput(attrs={'placeholder': 'Название вашего бренда'}),
            'description': forms.Textarea(attrs={'rows': 5, 'placeholder': 'Пара фраз, которые увидит покупатель'}),
            'pickup_address': forms.TextInput(attrs={'placeholder': 'Где забирать, если включите самовывоз'}),
        }

    def clean_name(self):
        return self.cleaned_data['name'].strip()

    def clean(self):
        cleaned = super().clean()
        address = (cleaned.get('pickup_address') or '').strip()
        if not _any_carrier(cleaned):
            raise forms.ValidationError('Отметьте, как отдаёте вещи: СДЭК, Яндекс Доставка, курьер или самовывоз.')
        if cleaned.get('offers_pickup') and not address:
            self.add_error('pickup_address', 'Для самовывоза нужен адрес мастерской.')
        cleaned['pickup_address'] = address
        return cleaned


class BrandMessageForm(forms.Form):
    sender_name = forms.CharField(label='Имя', max_length=120)
    sender_email = forms.EmailField(label='Почта для ответа', required=False)
    sender_telegram = forms.CharField(
        label='Telegram', required=False, max_length=64,
        widget=forms.TextInput(attrs={'placeholder': '@имя', 'autocomplete': 'off'}),
    )
    body = forms.CharField(
        label='Сообщение',
        max_length=2000,
        widget=forms.Textarea(attrs={'rows': 6, 'placeholder': 'Вопрос о размере, наличии или заказе'}),
    )

    def __init__(self, *args, lock_email=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['sender_email'].help_text = 'Достаточно почты или Telegram.'
        self.fields['sender_telegram'].help_text = 'Имя, которое вы сами напишете. Это не привязка чата бота.'
        if lock_email:
            self.fields['sender_email'].disabled = True
            self.fields['sender_email'].help_text = 'Ответ придёт на почту аккаунта. Подменить её в письме нельзя.'

    def clean_sender_name(self):
        name = ' '.join(self.cleaned_data['sender_name'].split())
        if len(name) < 2:
            raise forms.ValidationError('Напишите имя, чтобы менеджер понял, кто пишет.')
        return name

    def clean_sender_email(self):
        return (self.cleaned_data.get('sender_email') or '').strip().lower()

    def clean_sender_telegram(self):
        raw = (self.cleaned_data.get('sender_telegram') or '').strip()
        if not raw:
            return ''
        handle = raw
        for prefix in ('https://t.me/', 'http://t.me/', 'https://telegram.me/', 'tg://resolve?domain='):
            if handle.lower().startswith(prefix):
                handle = handle[len(prefix):]
                break
        handle = handle.split('?', 1)[0].split('/', 1)[0].lstrip('@')
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{4,31}', handle):
            raise forms.ValidationError('Напишите Telegram как @имя: латиница, цифры и _, от 5 символов.')
        return f'@{handle}'

    def clean_body(self):
        body = self.cleaned_data['body'].strip()
        if len(body) < 10:
            raise forms.ValidationError('Напишите вопрос чуть подробнее, хотя бы пару слов.')
        return body

    def clean(self):
        cleaned = super().clean()
        if not cleaned.get('sender_email') and not cleaned.get('sender_telegram'):
            raise forms.ValidationError('Оставьте почту или Telegram — достаточно одного.')
        return cleaned


class BrandReplyForm(forms.Form):
    reply = forms.CharField(
        label='Ответ покупателю',
        min_length=2,
        max_length=4000,
        widget=forms.Textarea(attrs={'rows': 5}),
    )

    def clean_reply(self):
        return self.cleaned_data['reply'].strip()


class BrandDeleteForm(forms.Form):
    brand_name = forms.CharField(label='Название бренда', max_length=120)
    password = forms.CharField(label='Пароль аккаунта', widget=forms.PasswordInput)

    def __init__(self, *args, user=None, brand=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.brand = brand

    def clean(self):
        data = super().clean()
        if data.get('brand_name') != self.brand.name:
            self.add_error('brand_name', 'Введите название бренда точно как указано на странице.')
        if data.get('password') and not self.user.check_password(data['password']):
            self.add_error('password', 'Неверный пароль.')
        return data


class ProductSizeForm(forms.Form):
    """Standard clothing sizes are chosen, not typed. A blank stock means the size is not offered."""

    def __init__(self, *args, product=None, **kwargs):
        self.product = product
        super().__init__(*args, **kwargs)
        existing = {}
        if product and product.pk:
            existing = {variant.size: variant.stock_quantity for variant in product.variants.all()}
        self.standard_sizes = SIZE_ORDER
        self.legacy_sizes = [size for size in existing if size not in SIZE_ORDER]
        for size in SIZE_ORDER:
            self._add_size(size, existing.get(size) if size in existing else None, size in existing)
        for index, size in enumerate(self.legacy_sizes):
            self.fields[f'legacy_name_{index}'] = forms.CharField(widget=forms.HiddenInput, initial=size)
            self._add_size(size, existing[size], True, prefix=f'legacy_{index}')

    def _add_size(self, size, stock, offered, prefix=None):
        key = prefix or size
        self.fields[f'offer_{key}'] = forms.BooleanField(label=size, required=False, initial=offered)
        self.fields[f'stock_{key}'] = forms.IntegerField(
            label=f'Остаток {size}',
            required=False,
            min_value=0,
            initial=stock,
            widget=forms.NumberInput(attrs={'min': 0, 'inputmode': 'numeric', 'aria-label': f'Остаток {size}'}),
        )

    @property
    def rows(self):
        rows = []
        for size in self.standard_sizes:
            rows.append(self._row(size, size, False))
        for index, size in enumerate(self.legacy_sizes):
            rows.append(self._row(f'legacy_{index}', size, True))
        return rows

    def _row(self, key, size, legacy):
        return {
            'size': size,
            'offer': self[f'offer_{key}'],
            'stock': self[f'stock_{key}'],
            'name': self[f'legacy_name_{key.removeprefix("legacy_")}'] if legacy else None,
            'legacy': legacy,
        }

    def clean(self):
        cleaned = super().clean()
        chosen = []
        for size in self.standard_sizes:
            self._take(cleaned, size, size, chosen)
        for index, size in enumerate(self.legacy_sizes):
            posted = (cleaned.get(f'legacy_name_{index}') or '').strip()
            if posted != size:
                continue
            self._take(cleaned, f'legacy_{index}', size, chosen)
        if not chosen and not self.errors:
            raise forms.ValidationError('Отметьте хотя бы один размер из ряда.')
        cleaned['sizes'] = chosen
        return cleaned

    def _take(self, cleaned, key, size, chosen):
        if not cleaned.get(f'offer_{key}'):
            return
        stock = cleaned.get(f'stock_{key}')
        if stock is None:
            self.add_error(f'stock_{key}', 'Укажите остаток, можно ноль.')
            return
        chosen.append((size, stock))

    def save(self, product):
        chosen = dict(self.cleaned_data['sizes'])
        existing = {variant.size: variant for variant in product.variants.all()}
        for size, stock in chosen.items():
            variant = existing.get(size)
            if variant is None:
                ProductVariant.objects.create(product=product, size=size, stock_quantity=stock)
            elif variant.stock_quantity != stock:
                variant.stock_quantity = stock
                variant.save(update_fields=['stock_quantity'])
        for size, variant in existing.items():
            if size not in chosen:
                variant.delete()


class ProductForm(forms.ModelForm):
    def __init__(self, *args, managed_brand=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.managed_brand = managed_brand
        self.fields['preorder_days'].required = False
        if managed_brand:
            self.fields.pop('brand')
            self.fields.pop('is_featured')
        else:
            self.fields['brand'].queryset = Brand.objects.filter(is_active=True, is_deleted=False) | Brand.objects.filter(pk=self.instance.brand_id)
            self.fields['brand'].required = True
            self.fields['brand'].empty_label = 'Выберите бренд'

    class Meta:
        model = Product
        fields = (
            'brand', 'title', 'description', 'composition', 'fit', 'care', 'weight_grams',
            'offers_cdek', 'offers_yandex', 'offers_courier', 'offers_pickup',
            'price', 'cover', 'color', 'is_available', 'allow_preorder', 'preorder_days', 'is_published', 'is_featured',
        )
        widgets = {
            'description': forms.Textarea(attrs={'rows': 6, 'placeholder': 'Расскажи о ткани, посадке, принте и уходе за вещью…'}),
            'composition': forms.TextInput(attrs={'placeholder': 'Например, 100% хлопок, 240 г/м²'}),
            'fit': forms.TextInput(attrs={'placeholder': 'Например, свободная'}),
            'care': forms.Textarea(attrs={'rows': 3, 'placeholder': 'Стирка, глажка, сушка'}),
            'weight_grams': forms.NumberInput(attrs={'min': 100, 'max': 30000, 'step': 1}),
            'title': forms.TextInput(attrs={'placeholder': 'Например, ECLIPSE / Oversized Tee'}),
            'price': forms.NumberInput(attrs={'min': '0.01', 'step': '0.01'}),
            'cover': forms.ClearableFileInput(attrs={'accept': 'image/jpeg,image/png,image/webp'}),
            'preorder_days': forms.NumberInput(attrs={'min': 1}),
        }

    def clean_price(self):
        price = self.cleaned_data['price']
        if price <= 0:
            raise forms.ValidationError('Цена должна быть больше нуля.')
        return price

    def clean_preorder_days(self):
        return self.cleaned_data.get('preorder_days') or 14

    def clean_weight_grams(self):
        weight = self.cleaned_data.get('weight_grams')
        if weight is None:
            raise forms.ValidationError('Укажите вес вещи в граммах.')
        if not 100 <= weight <= 30000:
            raise forms.ValidationError('Вес укажите в граммах: от 100 до 30000.')
        return weight

    def clean(self):
        cleaned = super().clean()
        if not _any_carrier(cleaned):
            raise forms.ValidationError('Отметьте СДЭК, Яндекс Доставку, курьера, самовывоз или несколько способов.')
        if cleaned.get('offers_pickup'):
            brand = self.managed_brand or cleaned.get('brand') or self.instance.brand
            address = (brand.pickup_address or '').strip() if brand is not None else ''
            if not address:
                self.add_error('offers_pickup', 'Сначала укажите адрес самовывоза в настройках бренда.')
        return cleaned
