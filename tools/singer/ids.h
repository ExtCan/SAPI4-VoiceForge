// ids.h - the plugin's name, version and class id.
#pragma once

#define VFS_NAME "VoiceForge Singer"
#define VFS_VENDOR "VoiceForge"
#define VFS_URL "https://github.com/ExtCan/SAPI4-VoiceForge"
#define VFS_VERSION "1.3.0"
#define VFS_VERSION_NUM 1, 3, 0, 0

// The class id never changes: FL Studio projects find the plugin by it. Four 32-bit parts (INLINE_UID
// takes four arguments, which one macro cannot give it).
#define VFS_CID1 0x88426CA7
#define VFS_CID2 0x8E0D4B7D
#define VFS_CID3 0xBA2EAE7A
#define VFS_CID4 0x817D2575

// The saved state: "VFSG", a version, then JSON (plugin.cpp).
#define VFS_STATE_MAGIC "VFSG"
#define VFS_STATE_VERSION 1
