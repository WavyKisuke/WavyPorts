"""Windows-compatible AES decryption helper for the Unreal Pak reader."""
from Crypto.Cipher import AES


def decrypt(key, data, iv=None):
    """AES ECB without an IV, CBC with a 16-byte IV; never removes padding."""
    if len(key) not in (16, 24, 32):
        raise ValueError("invalid AES key length")
    if not data or len(data) % AES.block_size:
        raise ValueError("AES input must contain complete 16-byte blocks")
    if iv is None:
        cipher = AES.new(key, AES.MODE_ECB)
    else:
        if len(iv) != AES.block_size:
            raise ValueError("invalid AES IV length")
        cipher = AES.new(key, AES.MODE_CBC, iv)
    return cipher.decrypt(data)
