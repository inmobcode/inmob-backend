from marshmallow import Schema, fields, validate


class RegisterAgencySchema(Schema):
    agency_name = fields.Str(
        required=True, data_key="agencyName", validate=validate.Length(min=2, max=200)
    )
    name = fields.Str(required=True, validate=validate.Length(min=2, max=200))
    email = fields.Email(required=True)
    password = fields.Str(required=True, load_only=True, validate=validate.Length(min=8))
    # The plan picked on the sign-up screen; Enterprise goes through sales instead.
    plan = fields.Str(load_default="trial", validate=validate.OneOf(("trial", "pro")))


class GoogleRegisterSchema(Schema):
    ticket = fields.Str(required=True, load_only=True)
    agency_name = fields.Str(
        required=True, data_key="agencyName", validate=validate.Length(min=2, max=200)
    )
    name = fields.Str(required=True, validate=validate.Length(min=2, max=200))
    plan = fields.Str(load_default="trial", validate=validate.OneOf(("trial", "pro")))


class LoginSchema(Schema):
    email = fields.Email(required=True)
    password = fields.Str(required=True, load_only=True)


class ForgotPasswordSchema(Schema):
    email = fields.Email(required=True)


class ResetPasswordSchema(Schema):
    email = fields.Email(required=True)
    code = fields.Str(required=True, load_only=True, validate=validate.Regexp(r"^\d{6}$"))
    password = fields.Str(required=True, load_only=True, validate=validate.Length(min=8))


class VerifyEmailSchema(Schema):
    email = fields.Email(required=True)
    code = fields.Str(required=True, load_only=True, validate=validate.Regexp(r"^\d{6}$"))


class VerifyResetCodeSchema(Schema):
    email = fields.Email(required=True)
    code = fields.Str(required=True, load_only=True, validate=validate.Regexp(r"^\d{6}$"))


class UpdateProfileSchema(Schema):
    name = fields.Str(validate=validate.Length(min=2, max=200))
    email = fields.Email()


class ChangePasswordSchema(Schema):
    current_password = fields.Str(
        required=True, data_key="currentPassword", load_only=True
    )
    new_password = fields.Str(
        required=True, data_key="newPassword", load_only=True, validate=validate.Length(min=8)
    )
