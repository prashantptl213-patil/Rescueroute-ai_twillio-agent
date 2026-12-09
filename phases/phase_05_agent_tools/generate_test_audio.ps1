# Generates spoken test prompts as 8 kHz mono 16-bit WAV (telephone rate) files with the
# Windows built-in speech synthesizer (no network, no extra services).
# Run with Windows PowerShell 5 (System.Speech is not available in pwsh 7):
#   powershell.exe -NoProfile -File phases\phase_05_agent_tools\generate_test_audio.ps1
param([string]$OutDir = (Join-Path $PSScriptRoot "test_audio"))
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech

$prompts = [ordered]@{
    "safe.wav"         = "Yes, I am safe. I am parked in a parking lot, away from the traffic."
    "problem.wav"      = "My car battery is dead. The car will not start."
    "vehicle.wav"      = "It is a blue Honda Civic."
    "location.wav"     = "I am at the Holyoke Mall, in Holyoke, Massachusetts."
    "yes_correct.wav"  = "Yes, that is correct."
    "yes_book.wav"     = "Yes, please book it."
    "thanks.wav"       = "No, that is all. Thank you very much."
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
