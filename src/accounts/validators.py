"""口令必须同时包含字母和数字。主责：李哲。对应 SEC-REQ-05。"""
from django.core.exceptions import ValidationError


class LetterAndDigitValidator:
    def validate(self, password, user=None):
        has_letter = any(character.isalpha() for character in password)
        has_digit = any(character.isdigit() for character in password)
        if not has_letter or not has_digit:
            raise ValidationError("口令须同时包含字母和数字")

    def get_help_text(self):
        return "口令须同时包含字母和数字"
