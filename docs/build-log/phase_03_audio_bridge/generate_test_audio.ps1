# Generates spoken test prompts as 8 kHz mono 16-bit WAV (telephone rate) files with the
# Windows built-in speech synthesizer (no network, no extra services).
# Run with Windows PowerShell 5 (System.Speech is not available in pwsh 7):
#   powershell.exe -NoProfile -File phases\phase_02_gemini_live\generate_test_audio.ps1
param([string]$OutDir = (Join-Path $PSScriptRoot "test_audio"))
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech

$prompts = [ordered]@{
    "01_battery.wav"   = "Hi. My car battery is dead and I am stuck in a supermarket parking lot. I am safe."
    "02_context.wav"   = "Sorry, can you remind me what I said was wrong with my car?"
    "03_long.wav"      = "Can you explain, in detail, every step of how roadside assistance works and everything you will need from me?"
    "04_barge_in.wav"  = "Wait, stop. Actually it is a flat tyre, not the battery."
}

New-Item -ItemType Directory -Force $OutDir | Out-Null
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    8000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    foreach ($name in $prompts.Keys) {
        $path = Join-Path $OutDir $name
        $synth.SetOutputToWaveFile($path, $format)
        $synth.Speak($prompts[$name])
        $synth.SetOutputToNull()
        Write-Host "wrote $path"
    }
} finally {
    $synth.Dispose()
}
