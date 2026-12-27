# Runs one Exchange Online cmdlet for m365.exchange (Stevens project,
# docs/areas/assistant/design/route-exchange.md), in Windows PowerShell 5.1.
#
# Standard input: the access token on the first line, then one line of JSON,
# {"script": <cmdlet>, "parameters": {...}}. Standard output, among PowerShell's own warnings: the line
# {"runner":"started"} just before the cmdlet runs, then one line that is the answer, {"runner":"done",
# "result":[...]} or {"runner":"failed", ...}. A process that ends without an answer has failed,
# whatever its exit code.
param([Parameter(Mandatory)][string]$UserPrincipalName)

# Global, because the Exchange module's functions see that scope and not this script's.
$global:ErrorActionPreference = 'Stop'
$global:ProgressPreference = 'SilentlyContinue'
$global:ConfirmPreference = 'None'
$global:StevensRefusal = $null

$json = [System.Text.StringBuilder]::new()

# Each call into the Exchange module has its warning, verbose, debug and information streams sent to
# nothing (3>$null 4>$null 5>$null 6>$null): PowerShell writes them to standard output, a warning's later
# lines and Write-Host's text bare, so a value from his mail there could stand for this script's answer.

function Add-JsonText([string]$text) {
  [void]$json.Append('"')
  foreach ($c in $text.ToCharArray()) {
    $code = [int]$c
    if ($code -lt 0x20 -or $code -gt 0x7E -or $code -eq 0x22 -or $code -eq 0x5C) {
      [void]$json.AppendFormat('\u{0:x4}', $code)
    }
    else { [void]$json.Append($c) }
  }
  [void]$json.Append('"')
}

# In place of ConvertTo-Json, which in Windows PowerShell writes a date as /Date(...)/, can wrap an array
# in an object, and leaves characters that the console's code page then loses.
function Add-Json($value, [int]$depth = 0) {
  if ($null -eq $value -or $value -is [DBNull]) { [void]$json.Append('null') }
  elseif ($value -is [bool]) { [void]$json.Append($(if ($value) { 'true' } else { 'false' })) }
  elseif ($value -is [datetime] -or $value -is [DateTimeOffset]) { Add-JsonText $value.ToString('o') }
  elseif ($value -is [enum]) { Add-JsonText "$value" }
  elseif ($value -is [ValueType] -and $value.GetType().IsPrimitive -and $value -isnot [char] -or $value -is [decimal]) {
    [void]$json.Append([Convert]::ToString($value, [cultureinfo]::InvariantCulture))
  }
  elseif ($value -is [string] -or $value -is [ValueType] -or $depth -ge 8) { Add-JsonText "$value" }
  elseif ($value -is [System.Collections.IDictionary]) {
    Add-JsonObject @($value.Keys | ForEach-Object { , @("$_", $value[$_]) }) $depth
  }
  elseif ($value -is [System.Collections.IEnumerable]) {
    [void]$json.Append('[')
    $first = $true
    foreach ($item in $value) {
      if (-not $first) { [void]$json.Append(',') }
      $first = $false
      Add-Json $item ($depth + 1)
    }
    [void]$json.Append(']')
  }
  elseif ($value -is [System.Management.Automation.PSCustomObject]) {
    Add-JsonObject @($value.PSObject.Properties | ForEach-Object { , @($_.Name, $_.Value) }) $depth
  }
  else { Add-JsonText "$value" }
}

function Add-JsonObject($pairs, [int]$depth) {
  [void]$json.Append('{')
  $first = $true
  foreach ($pair in $pairs) {
    if (-not $first) { [void]$json.Append(',') }
    $first = $false
    Add-JsonText $pair[0]
    [void]$json.Append(':')
    Add-Json $pair[1] ($depth + 1)
  }
  [void]$json.Append('}')
}

function Write-Line($line) {
  [void]$json.Clear()
  Add-Json $line
  [Console]::Out.WriteLine($json.ToString())
  [Console]::Out.Flush()
}

# ConvertFrom-Json gives objects, and a cmdlet takes a hashtable.
function ConvertTo-Parameter($value) {
  if ($value -is [System.Management.Automation.PSCustomObject]) {
    $table = @{}
    foreach ($property in $value.PSObject.Properties) {
      $table[$property.Name] = ConvertTo-Parameter $property.Value
    }
    return $table
  }
  if ($value -is [array]) { return , @($value | ForEach-Object { ConvertTo-Parameter $_ }) }
  return $value
}

# The HTTP status and Retry-After of an answer. PowerShell 7 and Windows PowerShell keep the headers in
# different types.
function Get-Refusal($response) {
  $after = $null
  $headers = $response.Headers
  if ($headers -is [System.Net.WebHeaderCollection]) { $after = $headers['Retry-After'] }
  elseif ($null -ne $headers) {
    $values = $null
    if ($headers.TryGetValues('Retry-After', [ref]$values)) { $after = @($values)[0] }
  }
  return @{ status = [int]$response.StatusCode; retry_after = $after }
}

function Write-Failure([string]$stage, $record, [string]$text) {
  $refusal = $global:StevensRefusal
  $type = ''
  $id = ''
  if ($null -ne $record) {
    $type = $record.Exception.GetType().FullName
    $id = $record.FullyQualifiedErrorId
    $text = $record.Exception.Message
    # A status that cannot be read is left out, so that the failure is still told.
    try {
      for ($e = $record.Exception; $null -eq $refusal -and $null -ne $e; $e = $e.InnerException) {
        if ($null -ne $e.Response) { $refusal = Get-Refusal $e.Response }
      }
    }
    catch { $refusal = $null }
  }
  if ($null -eq $refusal) { $refusal = @{ status = $null; retry_after = $null } }
  Write-Line ([ordered]@{
      runner = 'failed'; stage = $stage; cmdlet = $cmdlet; type = $type; id = $id; text = $text
      status = $refusal.status; retry_after = $refusal.retry_after
    })
}

$token = [Console]::In.ReadLine()
$request = [Console]::In.ReadLine() | ConvertFrom-Json
$cmdlet = [string]$request.script
$parameters = ConvertTo-Parameter $request.parameters

$stage = 'load'
$connected = $false
try {
  Import-Module ExchangeOnlineManagement 3>$null 4>$null 5>$null 6>$null

  $stage = 'connect'
  Connect-ExchangeOnline -AccessToken $token -UserPrincipalName $UserPrincipalName -ShowBanner:$false -CommandName $cmdlet 3>$null 4>$null 5>$null 6>$null
  $connected = $true
  $token = $null

  # The module Connect-ExchangeOnline makes tries each cmdlet again, a change included, up to five times,
  # also after a 504, by which the change may have been made. It asks this function for the wait, and -1
  # means that it does not try again. Its error drops the HTTP status, so that is kept here.
  $stage = 'prepare'
  $module = @(Get-Module | Where-Object { $_.Name -like 'tmpEXO*' })
  if ($module.Count -ne 1 -or -not (& $module[0] { Test-Path function:script:Get-WaitTimeForRetry })) {
    Write-Failure $stage $null "the Exchange module's own retries could not be switched off"
    return
  }
  & $module[0] {
    param($getRefusal)
    $script:StevensGetRefusal = $getRefusal
    function script:Get-WaitTimeForRetry {
      param($ErrorObject, $retryCount)
      $response = $ErrorObject.Exception.Response
      # A status that cannot be read must not stop the -1, as in Write-Failure (F6).
      try { if ($null -ne $response) { $global:StevensRefusal = & $script:StevensGetRefusal $response } }
      catch { $global:StevensRefusal = $null }
      return -1
    }
  } ${function:Get-Refusal}

  # Only what the made module holds can run, never another command of PowerShell's: a function the module
  # itself defines, and not an alias it exports, which could lead to any command.
  $command = $module[0].ExportedCommands[$cmdlet]
  $own = $null -ne $command -and $command.CommandType -eq 'Function' -and $command.Module -eq $module[0]
  if (-not $own) {
    Write-Failure 'roles' $null "$cmdlet is not among the cmdlets his Exchange roles give him"
    return
  }

  # A common parameter, such as ErrorAction or WhatIf, could make a failure or a change not made read as
  # done, and PowerShell binds a parameter's alias or any shortening of its name too. So each key must be
  # the full name of one of the cmdlet's own parameters; a key that binds to nothing is left for
  # PowerShell to refuse, as one his roles leave out.
  $common = [System.Management.Automation.PSCmdlet]::CommonParameters +
  [System.Management.Automation.PSCmdlet]::OptionalCommonParameters
  foreach ($key in @($parameters.Keys)) {
    $own = @($command.Parameters.Keys | Where-Object { $_ -eq $key }).Count -eq 1
    $binds = @($command.Parameters.Values | Where-Object {
        $_.Name.StartsWith($key, [StringComparison]::OrdinalIgnoreCase) -or $_.Aliases -contains $key
      }).Count -gt 0
    if (($common -contains $key) -or (-not $own -and $binds)) {
      Write-Failure 'parameters' $null "$key is not the full name of one of the parameters of $cmdlet that the assistant may pass"
      return
    }
  }

  $stage = 'cmdlet'
  Write-Line @{ runner = 'started' }
  $result = @(& $command @parameters 3>$null 4>$null 5>$null 6>$null)
  if ($null -ne $global:StevensRefusal) {
    Write-Failure $stage $null 'Exchange refused the request, and its module raised no error'
    return
  }
  Write-Line ([ordered]@{ runner = 'done'; result = $result })
}
catch { Write-Failure $stage $_ '' }
finally {
  if ($connected) { try { Disconnect-ExchangeOnline -Confirm:$false 3>$null 4>$null 5>$null 6>$null } catch { } }
}
