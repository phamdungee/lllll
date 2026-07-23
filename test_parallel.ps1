$phones = @("0774391888", "0564265439", "0912345678")
$jobs = $phones | ForEach-Object {
    $phone = $_
    Start-Job -ScriptBlock {
        param($p)
        $start = Get-Date
        try {
            $body = "{""phone"":""$p"",""timeoutMs"":20000}"
            $r = Invoke-RestMethod -Uri "http://localhost:8443/api/shopee/phone/check" -Method POST -Body $body -ContentType "application/json" -Headers @{"User-Agent"="Mozilla/5.0"} -TimeoutSec 25
            $elapsed = [math]::Round(((Get-Date) - $start).TotalSeconds, 2)
            "$p => success=$($r.success) input_type=$($r.input_type) attempts=$($r.attempts.Count) error=$($r.error) time=${elapsed}s"
        } catch {
            $elapsed = [math]::Round(((Get-Date) - $start).TotalSeconds, 2)
            "$p => ERROR: $($_.Exception.Message) time=${elapsed}s"
        }
    } -ArgumentList $phone
}
$start = Get-Date
$results = $jobs | Wait-Job | Receive-Job
$total = [math]::Round(((Get-Date) - $start).TotalSeconds, 2)
$jobs | Remove-Job
Write-Host "=== KET QUA (tong: ${total}s) ==="
$results | ForEach-Object { Write-Host $_ }
