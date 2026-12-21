# Windows PowerShell 5.1, STA, noninteractive. The parent owns the overall deadline.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$clock = [Diagnostics.Stopwatch]::StartNew()
$script:failed = $false
$script:loaded = $false
$controller = $null
$form = $null
function Invoke-MessagePump {
    [Windows.Forms.Application]::DoEvents()
    if ($script:failed -or $clock.ElapsedMilliseconds -gt 4800) { throw 'Unavailable' }
    Start-Sleep -Milliseconds 20
}
function Wait-WebTask($task) {
    while (!$task.IsCompleted) { Invoke-MessagePump }
    $task.GetAwaiter().GetResult()
}
try {
    $request = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
    $dir = $request.sdk
    $page = [uri]$request.page
    $api = [uri]$request.api
    if ($page.Scheme -ne 'https' -or $page.Host -notmatch '^[a-z0-9-]+\.sharepoint\.com$' -or
        $api.GetLeftPart('Authority') -ne $page.GetLeftPart('Authority')) { throw 'Invalid target' }
    foreach ($name in @('Microsoft.Web.WebView2.Core.dll','WebView2Loader.dll')) {
        $file = Join-Path $dir $name
        if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw 'Missing SDK' }
        $signature = Get-AuthenticodeSignature -LiteralPath $file
        if ($signature.Status -ne 'Valid' -or
            $signature.SignerCertificate.GetNameInfo('SimpleName',$false) -ne 'Microsoft Corporation') {
            throw 'Unverified SDK'
        }
    }
    Add-Type -AssemblyName System.Windows.Forms
    $null = [Reflection.Assembly]::LoadFrom((Join-Path $dir 'Microsoft.Web.WebView2.Core.dll'))
    $type = [Microsoft.Web.WebView2.Core.CoreWebView2Environment]
    $type::SetLoaderDllFolderPath($dir)
    $options = [Microsoft.Web.WebView2.Core.CoreWebView2EnvironmentOptions]::new()
    $options.AllowSingleSignOnUsingOSPrimaryAccount = $true
    $form = [Windows.Forms.Form]::new()
    $environment = Wait-WebTask ($type::CreateAsync($null, $request.profile, $options))
    $controller = Wait-WebTask ($environment.CreateCoreWebView2ControllerAsync($form.Handle))
    $controller.IsVisible = $false
    $web = $controller.CoreWebView2
    $web.Settings.AreDefaultScriptDialogsEnabled = $false
    $web.Settings.AreHostObjectsAllowed = $false
    $web.Settings.IsWebMessageEnabled = $false
    $web.Settings.IsPasswordAutosaveEnabled = $false
    $web.Settings.IsGeneralAutofillEnabled = $false
    $web.add_PermissionRequested({param($s,$e) $e.State='Deny'})
    $web.add_NewWindowRequested({param($s,$e) $e.Handled=$true; $script:failed=$true})
    $web.add_DownloadStarting({param($s,$e) $e.Cancel=$true; $script:failed=$true})
    $web.add_BasicAuthenticationRequested({param($s,$e) $e.Cancel=$true; $script:failed=$true})
    $web.add_ClientCertificateRequested({param($s,$e) $e.Cancel=$true; $e.Handled=$true; $script:failed=$true})
    $web.add_LaunchingExternalUriScheme({param($s,$e) $e.Cancel=$true; $script:failed=$true})
    $web.add_NavigationStarting({
        param($s,$e)
        $script:loaded=$false
        $dest=[uri]$e.Uri
        if ($dest.Scheme -ne 'https' -or !$dest.IsDefaultPort -or $dest.UserInfo -or
            $dest.Host -notin @($page.Host,'login.microsoftonline.com','login.microsoft.com','login.windows.net')) {
            $e.Cancel=$true
            $script:failed=$true
        }
    })
    $web.add_NavigationCompleted({
        param($s,$e)
        if (!$e.IsSuccess -or $e.HttpStatusCode -ge 400) { $script:failed=$true }
        else { $script:loaded=$true }
    })
    $web.Navigate($request.page)
    do {
        Invoke-MessagePump
        $here = [uri]$web.Source
    } until ($script:loaded -and $here.GetLeftPart('Path') -ieq $page.GetLeftPart('Path'))
    $code = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'listing.js'))
    $argument = ConvertTo-Json -InputObject $request.api -Compress
    $start = "window.__zipListing=null; $code($argument).then(value=>window.__zipListing=value); true"
    if ((Wait-WebTask ($web.ExecuteScriptAsync($start))) -ne 'true') { throw 'Listing failed' }
    do {
        Invoke-MessagePump
        if (!$script:loaded -or ([uri]$web.Source).GetLeftPart('Path') -ine $page.GetLeftPart('Path')) {
            throw 'Page changed'
        }
        $result = Wait-WebTask ($web.ExecuteScriptAsync('window.__zipListing'))
    } until ($result -and $result -ne 'null')
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    [Console]::Out.Write($result)
} catch {
    exit 1
} finally {
    if ($controller) { $controller.Close() }
    if ($form) { $form.Dispose() }
}
