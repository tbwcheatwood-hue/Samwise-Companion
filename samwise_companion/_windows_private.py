"""Read-only ACL checks for a local Windows data tree; never rewrite an ACL."""

import ctypes
import re
from ctypes import wintypes as wt
from functools import lru_cache


@lru_cache(maxsize=1)
def _api():
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    ptr = ctypes.c_void_p
    adv.GetNamedSecurityInfoW.argtypes = [wt.LPCWSTR, wt.DWORD, wt.DWORD] + [ctypes.POINTER(ptr)] * 5
    adv.GetNamedSecurityInfoW.restype = wt.DWORD
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ptr, wt.DWORD, wt.DWORD, ctypes.POINTER(wt.LPWSTR), ctypes.POINTER(wt.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [ptr, ctypes.POINTER(wt.LPWSTR)]
    adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    adv.GetTokenInformation.argtypes = [wt.HANDLE, wt.DWORD, ptr, wt.DWORD, ctypes.POINTER(wt.DWORD)]
    kernel.GetCurrentProcess.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    kernel.LocalFree.argtypes = [ptr]
    kernel.LocalFree.restype = ptr
    kernel.GetDriveTypeW.argtypes = [wt.LPCWSTR]
    return adv, kernel


@lru_cache(maxsize=1)
def _account_sid():
    adv, kernel = _api()
    token = wt.HANDLE()
    if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = wt.DWORD()
        adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        if not size.value:
            raise ctypes.WinError(ctypes.get_last_error())
        buf = ctypes.create_string_buffer(size.value)
        if not adv.GetTokenInformation(token, 1, buf, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = ctypes.c_void_p.from_buffer(buf)
        text = wt.LPWSTR()
        if not adv.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return text.value
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.CloseHandle(token)


def check_private(path):
    """Require a private owner and an explicit, understood allow-list DACL.

    Administrators and SYSTEM remain trusted Windows principals. Reject
    unknown ACE types rather than approximate effective-access semantics.
    """
    adv, kernel = _api()
    if kernel.GetDriveTypeW(path.anchor) != 3:  # DRIVE_FIXED
        raise ValueError("data requires a fixed local drive with Windows ACLs")
    sd = ctypes.c_void_p()
    status = adv.GetNamedSecurityInfoW(str(path), 1, 5, None, None, None, None,
                                       ctypes.byref(sd))  # SE_FILE_OBJECT; OWNER | DACL
    if status:
        raise ctypes.WinError(status)
    try:
        text = wt.LPWSTR()
        if not adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                sd, 1, 5, ctypes.byref(text), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            sddl = text.value
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.LocalFree(sd)
    owner, sep, dacl = sddl.partition("D:")
    trusted = {_account_sid(), "BA", "SY"}
    if not sep or owner.removeprefix("O:") not in trusted:
        raise ValueError("unexpected data owner or missing DACL")
    # No NULL DACL, object-specific grants or unparsed trailing material.
    acl = re.fullmatch(r"[A-Z]*(\([^()]+\)(?:\([^()]+\))*)", dacl)
    if not acl:
        raise ValueError("private DACL unavailable")
    inherited_by_files = False
    for ace in re.findall(r"\(([^()]+)\)", acl[1]):
        parts = ace.split(";")
        if len(parts) != 6 or parts[0] != "A" or parts[5] not in trusted | {"OW"}:
            raise ValueError("DACL grants access outside the private account policy")
        inherited_by_files |= "OI" in parts[1]  # OBJECT_INHERIT_ACE
    if path.is_dir() and not inherited_by_files:
        raise ValueError("directory DACL does not protect new child files")
