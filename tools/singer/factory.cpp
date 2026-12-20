// factory.cpp - what FL Studio finds in VoiceForge Singer.vst3: one instrument, VoiceForge Singer.
#include "public.sdk/source/main/pluginfactory.h"
#include "pluginterfaces/vst/ivstaudioprocessor.h"
#include "pluginterfaces/vst/ivstcomponent.h"

#include "ids.h"
#include "plugin.h"

BEGIN_FACTORY_DEF(VFS_VENDOR, VFS_URL, "")

DEF_CLASS2(INLINE_UID(VFS_CID1, VFS_CID2, VFS_CID3, VFS_CID4), PClassInfo::kManyInstances, kVstAudioEffectClass, VFS_NAME, Vst::kDistributable,
           Vst::PlugType::kInstrumentSynth, VFS_VERSION, kVstVersionString, vfs::SingerPlugin::createInstance)

END_FACTORY
