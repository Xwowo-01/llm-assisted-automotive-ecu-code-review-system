"""DeepSeek credentials scoped to the current Windows user."""
import ctypes
from ctypes import wintypes as wt
import os


class Credential(ctypes.Structure):
    _fields_ = [("Flags",wt.DWORD), ("Type",wt.DWORD), ("TargetName",wt.LPWSTR),
                ("Comment",wt.LPWSTR), ("LastWritten",wt.FILETIME), ("CredentialBlobSize",wt.DWORD),
                ("CredentialBlob",ctypes.c_void_p), ("Persist",wt.DWORD), ("AttributeCount",wt.DWORD),
                ("Attributes",ctypes.c_void_p), ("TargetAlias",wt.LPWSTR), ("UserName",wt.LPWSTR)]


TARGET = "AutoMIL/ReviewStudio/DeepSeek"


def read_key():
    if os.name != "nt":
        return ""
    api = ctypes.WinDLL("Advapi32", use_last_error=True)
    ptr = ctypes.POINTER(Credential)()
    api.CredReadW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.POINTER(Credential))]
    if not api.CredReadW(TARGET, 1, 0, ctypes.byref(ptr)):
        return ""
    try:
        return ctypes.string_at(ptr.contents.CredentialBlob, ptr.contents.CredentialBlobSize).decode("utf8")
    finally:
        api.CredFree.argtypes = [ctypes.c_void_p]
        api.CredFree(ptr)


def remember_key(key):
    api = ctypes.WinDLL("Advapi32", use_last_error=True)
    encoded = key.encode("utf8")
    buf = ctypes.create_string_buffer(encoded)
    cred = Credential(Type=1, TargetName=TARGET, CredentialBlobSize=len(encoded),
                      CredentialBlob=ctypes.cast(buf,ctypes.c_void_p), Persist=2, UserName="DeepSeek")
    api.CredWriteW.argtypes = [ctypes.POINTER(Credential), wt.DWORD]
    if not api.CredWriteW(ctypes.byref(cred),0):
        raise ctypes.WinError(ctypes.get_last_error())
