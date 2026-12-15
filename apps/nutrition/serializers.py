from rest_framework import serializers
from .models import (
    NutritionistProfile, NutritionPlan,
    MealLog, WaterIntake, DexaScan,
)


# ============================================
# NUTRITIONIST USER (nested)
# ============================================
class NutritionistUserSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    email = serializers.EmailField()
    full_name = serializers.SerializerMethodField()
    avatar = serializers.SerializerMethodField()

    def get_full_name(self, obj):
        # Works with any User model — tries full_name attr, falls back to first+last, then email
        if hasattr(obj, 'full_name') and obj.full_name:
            return obj.full_name
        first = getattr(obj, 'first_name', '') or ''
        last = getattr(obj, 'last_name', '') or ''
        name = f"{first} {last}".strip()
        return name or obj.email

    def get_avatar(self, obj):
        # Avatar may be a URLField, ImageField, or missing entirely
        avatar = getattr(obj, 'avatar', None)
        if not avatar:
            return None
        # ImageField returns FieldFile — call .url
        if hasattr(avatar, 'url'):
            try:
                return avatar.url
            except Exception:
                return None
        return str(avatar)


class NutritionistProfileSerializer(serializers.ModelSerializer):
    user = NutritionistUserSerializer(read_only=True)
    is_featured = serializers.SerializerMethodField()

    class Meta:
        model = NutritionistProfile
        fields = [
            'id', 'user', 'title', 'title_ar', 'credentials', 'credentials_ar', 'bio', 'bio_ar', 'photo_url',
            'is_verified', 'is_accepting_clients', 'specialties', 'specialties_ar',
            'rating', 'total_reviews', 'total_clients',
            'years_experience', 'hourly_rate', 'is_featured',
        ]

    def get_is_featured(self, obj):
        # Top verified nutritionist with rating >= 4.5 is featured
        return bool(obj.is_verified and float(obj.rating or 0) >= 4.5)


# ============================================
# NUTRITION PLAN
# ============================================
class NutritionPlanSerializer(serializers.ModelSerializer):
    nutritionist_name = serializers.SerializerMethodField()
    nutritionist_credentials = serializers.CharField(
        source='nutritionist.credentials', read_only=True
    )
    nutritionist_avatar = serializers.SerializerMethodField()
    nutritionist_id = serializers.IntegerField(read_only=True)

    class Meta:
        model = NutritionPlan
        fields = [
            'id', 'name', 'goal', 'status', 'price',
            'target_calories', 'target_protein_g', 'target_carbs_g', 'target_fats_g',
            'target_water_ml',
            'cycle_weeks', 'started_at', 'ends_at',
            'notes', 'reviewed_at',
            'nutritionist_id', 'nutritionist_name', 'nutritionist_credentials', 'nutritionist_avatar',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at', 'started_at', 'reviewed_at']

    def get_nutritionist_name(self, obj):
        u = obj.nutritionist.user
        if hasattr(u, 'full_name') and u.full_name:
            return u.full_name
        name = f"{getattr(u, 'first_name', '')} {getattr(u, 'last_name', '')}".strip()
        return name or u.email

    def get_nutritionist_avatar(self, obj):
        u = obj.nutritionist.user
        avatar = getattr(u, 'avatar', None)
        if not avatar:
            return None
        if hasattr(avatar, 'url'):
            try:
                return avatar.url
            except Exception:
                return None
        return str(avatar)


# ============================================
# MEAL LOG
# ============================================
class MealLogSerializer(serializers.ModelSerializer):
    meal_label = serializers.CharField(source='get_meal_type_display', read_only=True)

    class Meta:
        model = MealLog
        fields = [
            'id', 'meal_type', 'meal_label', 'description', 'photo_url',
            'calories', 'protein_g', 'carbs_g', 'fats_g',
            'logged_at', 'logged_date',
        ]
        read_only_fields = ['id', 'logged_at', 'logged_date']
        extra_kwargs = {
            'meal_type': {'error_messages': {'required': 'Choose which meal this is.',
                                             'invalid_choice': 'Choose which meal this is.',
                                             'blank': 'Choose which meal this is.'}},
            'description': {'error_messages': {'required': 'Say what you ate (at least 2 characters).',
                                               'blank': 'Say what you ate (at least 2 characters).',
                                               'max_length': 'Keep it under 200 characters.'}},
        }

    # field → (lowest, highest, whole number?, message when outside); a real meal stays within these.
    LIMITS = {
        'calories': (1, 5000, True, 'Calories: enter a whole number from 1 to 5000.'),
        'protein_g': (0, 500, False, 'Protein: enter 0–500 g.'),
        'carbs_g': (0, 1000, False, 'Carbs: enter 0–1000 g.'),
        'fats_g': (0, 500, False, 'Fat: enter 0–500 g.'),
    }

    def to_internal_value(self, data):
        errors, clean = {}, {}
        if not self.partial and 'calories' not in data:
            errors['calories'] = 'Enter the calories of this meal.'
        for field, (lo, hi, whole, message) in self.LIMITS.items():
            if field not in data:
                continue
            raw = str(data.get(field) if data.get(field) is not None else '').strip()
            if raw == '':
                if field == 'calories':
                    errors[field] = 'Enter the calories of this meal.'
                else:
                    clean[field] = 0
                continue
            try:
                value = float(raw)
            except ValueError:
                errors[field] = message
                continue
            if value != value or not lo <= value <= hi or (whole and value != int(value)):
                errors[field] = message
            elif not whole and round(value, 1) != value:
                errors[field] = 'Use at most one decimal (e.g. 22.5).'
            else:
                clean[field] = int(value) if whole else value
        merged = {k: data.get(k) for k in data.keys()}
        merged.update(clean)
        try:
            values = super().to_internal_value(merged)
        except serializers.ValidationError as exc:
            if isinstance(exc.detail, dict):
                exc.detail.update({k: [v] for k, v in errors.items()})
            raise
        if errors:
            raise serializers.ValidationError(errors)
        return values

    def validate_description(self, value):
        text = ' '.join(str(value or '').split())
        if len(text) < 2:
            raise serializers.ValidationError('Say what you ate (at least 2 characters).')
        return text

    def validate(self, attrs):
        if not self.partial and 'calories' not in attrs:
            raise serializers.ValidationError({'calories': 'Enter the calories of this meal.'})
        return attrs


# ============================================
# WATER
# ============================================
class WaterIntakeSerializer(serializers.ModelSerializer):
    class Meta:
        model = WaterIntake
        fields = ['id', 'date', 'amount_ml']


# ============================================
# DEXA
# ============================================
class DexaScanSerializer(serializers.ModelSerializer):
    class Meta:
        model = DexaScan
        fields = [
            'id', 'scan_date', 'weight_kg', 'body_fat_percent',
            'lean_mass_kg', 'fat_mass_kg', 'visceral_fat_kg',
            'notes', 'report_url',
        ]
        read_only_fields = ['id', 'scan_date']