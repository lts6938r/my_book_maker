function Show-Tree {
    param(
        [string]$Path = ".",
        [int]$Depth = 5,
        [string]$Indent = "",
        [string[]]$ExcludeDirs = @(".venv", "node_modules", "__pycache__")
    )
    
    $items = Get-ChildItem -Path $Path | Where-Object { 
        $_.Name -notin $ExcludeDirs 
    }
    
    $count = $items.Count
    $i = 0
    
    foreach ($item in $items) {
        $i++
        $isLast = $i -eq $count
        $prefix = if ($isLast) { "└── " } else { "├── " }
        $indentPrefix = if ($isLast) { "    " } else { "│   " }
        
        Write-Host "$Indent$prefix$($item.Name)"
        
        if ($item.PSIsContainer -and $Depth -gt 0) {
            Show-Tree -Path $item.FullName -Depth ($Depth - 1) -Indent "$Indent$indentPrefix" -ExcludeDirs $ExcludeDirs
        }
    }
}


# 或者自定义排除列表
Show-Tree -ExcludeDirs @(".venv", "node_modules", ".git","__pycache__"," .pytest_cache")