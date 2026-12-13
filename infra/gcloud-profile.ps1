# Use a separate gcloud profile for this project, in the current terminal only.
# Cloud credentials for this project stay apart from any other gcloud setup on the machine.
# Contains no secrets.
#
# Usage (note the leading dot, which applies the variables to your terminal):
#   . .\infra\gcloud-profile.ps1

$env:CLOUDSDK_CONFIG = Join-Path $HOME ".gcloud-bmkg"

# Terraform reads this file; it exists after "gcloud auth application-default login".
$adc = Join-Path $env:CLOUDSDK_CONFIG "application_default_credentials.json"
if (Test-Path $adc) {
    $env:GOOGLE_APPLICATION_CREDENTIALS = $adc
}

Write-Host "gcloud profile: $env:CLOUDSDK_CONFIG (this terminal only)"
