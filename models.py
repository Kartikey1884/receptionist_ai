from pydantic import BaseModel


class CallRequest(BaseModel):
    phone_number: str
    agent: str
    class Config:
        schema_extra = {
            "example": {
                "phone_number": "+1234567890"
            }
        }