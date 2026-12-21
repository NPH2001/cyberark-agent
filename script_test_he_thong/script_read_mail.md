# Nhập thông tin xác thực
#$cred = Get-Credential
# Lay duong dan luu file
#($pwd).path
# Lưu thông tin xác thực vào tệp XML
#$cred | Export-Clixml -Path "C:\Users\adminips\Desktop\cred_Apr02.xml"
 
#Import file Cred va dang nhap CyberArk
#$cred = Import-Clixml -Path "C:\Users\adminips\Desktop\cred_Apr01.xml"
#New-PASSession -Credential $cred -BaseURI https://pas8.abbank.vn/PasswordVault -type CyberArk -SkipCertificateCheck
#Loop 
While ($true)
{
Get-Date
Write-Output "Start: $(Get-Date)" >> C:\Users\adminips\Desktop\Approve_Outlook.log
 
# Tạo đối tượng Outlook COM
$outlook = New-Object -ComObject Outlook.Application
# Lấy thông tin session hiện tại
$namespace = $outlook.GetNamespace("MAPI")
# Mở hộp thư (Inbox)
$inbox = $namespace.GetDefaultFolder([Microsoft.Office.Interop.Outlook.OlDefaultFolders]::olFolderInbox)
# Lấy các email trong thư mục Inbox
$messages = $inbox.Items
# Đọc các email (số lượng email sẽ được giới hạn ở đây, ví dụ là 10 email gần nhất)
$counter = 0
foreach ($message in $messages) {
    if ($message.UnRead -eq $true) # and $message -is [Microsoft.Office.Interop.Outlook.MailItem])
    {
        #Write-Host "Subject: " $message.Subject
        #Write-Host "Received: " $message.ReceivedTime
        #Write-Host "Sender: " $message.SenderName
        #Write-Host "Body: " $message.Body
        #Write-Host "--------------------------------------"
 
        #Filter cac Pas1, Pas4, Pas6, Pas8 qua subject
        $message_subject = $message.Subject

 
        # Định nghĩa pattern PAS4 bạn muốn tìm kiếm
        $pattern = 'RE: PAS4_Notification:'
        # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
        if ($message_subject -match $pattern) {
            # Trim để loại bỏ khoảng trắng
            #$subject = $matches[1].Trim()

            Write-Host "subject name PAS4: " $message_subject
            #==================
 
            $message_body = $message.Body

 
            # Định nghĩa pattern bạn muốn tìm kiếm
            $pattern = 'Safe:'
            # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
            if ($message_body -match "$pattern\s*([^`r?`n]*)") {
                # Trim để loại bỏ khoảng trắng
                    $Safe = $matches[1].Trim()     
                } else {
                Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
                }
             Write-Host "SafeName: " $Safe
 
        # Định nghĩa pattern bạn muốn tìm kiếm
        $pattern = 'Request Id:'
        # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
        if ($message_body -match "$pattern\s*([^`r?`n]*)") {
            # Trim để loại bỏ khoảng trắng
            $RequestID = $matches[1].Trim()            
        } else {
            Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
        }
        Write-Host "RequestID: " $RequestID
 
        # Định nghĩa pattern bạn muốn tìm kiếm
        $pattern = 'OK'
        # Sử dụng regex để tìm giá trị ngay sau pattern
        if ($message_body -match $pattern) {   
            $Reason=$message.SenderName + " :OK"
        } else {
            $Reason="Not Confirm"
        }
        Write-Host "Reason: " $Reason
        $RequestID = $Safe + "_" + $RequestID
 
        #Approve Lv02 request tren CyberArk
        #Import file Cred va dang nhap CyberArk
        $cred = Import-Clixml -Path "C:\Users\adminips\Desktop\cred_Apr02.xml"
        New-PASSession -Credential $cred -BaseURI https://pas4.abbank.vn/PasswordVault -type CyberArk -SkipCertificateCheck
        #$RequestID = "Security_62"
 
        try {
            $PASRequestDetail = Get-PASRequestDetail -RequestType IncomingRequests -RequestID $RequestID
            if ($PASRequestDetail.CurrentConfirmationLevel -eq 2)
                {
                Approve-PASRequest -RequestID $RequestID -Reason "Approve02 - $Reason"
                } 
            }
        catch{
        Write-Host "An error occurred approver_lv2!" #>> C:\Users\adminips\Desktop\Approve_Outlook.log
        }           
        #Dong session ket noi CyberArk approver_lv2
        Close-PASSession
 
 
        #Approve Lv01 request tren CyberArk
        #Import file Cred va dang nhap CyberArk
        $cred = Import-Clixml -Path "C:\Users\adminips\Desktop\cred_Apr01.xml"
        New-PASSession -Credential $cred -BaseURI https://pas4.abbank.vn/PasswordVault -type CyberArk -SkipCertificateCheck
        #$RequestID = "ADMIN_24"
        #Get-PASRequest -RequestType IncomingRequests -OnlyWaiting $true -Expired $false
 
        try {
            $PASRequestDetail = Get-PASRequestDetail -RequestType IncomingRequests -RequestID $RequestID
            if ($PASRequestDetail.CurrentConfirmationLevel -eq 1 )
                {
                Approve-PASRequest -RequestID $RequestID -Reason "Approve01 - $Reason"
                }                   
        }
        catch{
        Write-Host "An error occurred approver_lv1!" #>> C:\Users\adminips\Desktop\Approve_Outlook.log
        } 
        #Dong session ket noi CyberArk approver_lv1
        Close-PASSession
        #Doi trang thai message chua doc sang da doc
        $message.UnRead = $false
        $message.Save()  # Save changes
            #==================
        } else {
            Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
        }
 
 
               
        # Định nghĩa pattern PAS8 bạn muốn tìm kiếm
        $pattern = 'RE: PAS8_Notification:'
        # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
        if ($message_subject -match $pattern) {
            # Trim để loại bỏ khoảng trắng
            #$subject = $matches[1].Trim()

            Write-Host "subject name PAS8: " $message_subject
            #==================
 
            $message_body = $message.Body

 
            # Định nghĩa pattern bạn muốn tìm kiếm
            $pattern = 'Safe:'
            # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
            if ($message_body -match "$pattern\s*([^`r?`n]*)") {
                # Trim để loại bỏ khoảng trắng
                    $Safe = $matches[1].Trim()     
                } else {
                Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
                }
             Write-Host "SafeName: " $Safe
 
        # Định nghĩa pattern bạn muốn tìm kiếm
        $pattern = 'Request Id:'
        # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
        if ($message_body -match "$pattern\s*([^`r?`n]*)") {
            # Trim để loại bỏ khoảng trắng
            $RequestID = $matches[1].Trim()            
        } else {
            Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
        }
        Write-Host "RequestID: " $RequestID
 
        # Định nghĩa pattern bạn muốn tìm kiếm
        $pattern = 'OK'
        # Sử dụng regex để tìm giá trị ngay sau pattern
        if ($message_body -match $pattern) {   
            $Reason=$message.SenderName + " :OK"
        } else {
            $Reason="Not Confirm"
        }
        Write-Host "Reason: " $Reason
        $RequestID = $Safe + "_" + $RequestID
 
        #Approve Lv02 request tren CyberArk
        #Import file Cred va dang nhap CyberArk
        $cred = Import-Clixml -Path "C:\Users\adminips\Desktop\cred_Apr02.xml"
        New-PASSession -Credential $cred -BaseURI https://pas8.abbank.vn/PasswordVault -type CyberArk -SkipCertificateCheck
        #$RequestID = "Security_62"
 
        try {
            $PASRequestDetail = Get-PASRequestDetail -RequestType IncomingRequests -RequestID $RequestID
            if ($PASRequestDetail.CurrentConfirmationLevel -eq 2)
                {
                Approve-PASRequest -RequestID $RequestID -Reason "Approve02 - $Reason"
                } 
            }
        catch{
        Write-Host "An error occurred approver_lv2!" #>> C:\Users\adminips\Desktop\Approve_Outlook.log
        }           
        #Dong session ket noi CyberArk approver_lv2
        Close-PASSession
 
 
        #Approve Lv01 request tren CyberArk
        #Import file Cred va dang nhap CyberArk
        $cred = Import-Clixml -Path "C:\Users\adminips\Desktop\cred_Apr01.xml"
        New-PASSession -Credential $cred -BaseURI https://pas8.abbank.vn/PasswordVault -type CyberArk -SkipCertificateCheck
        #$RequestID = "ADMIN_24"
        #Get-PASRequest -RequestType IncomingRequests -OnlyWaiting $true -Expired $false
 
        try {
            $PASRequestDetail = Get-PASRequestDetail -RequestType IncomingRequests -RequestID $RequestID
            if ($PASRequestDetail.CurrentConfirmationLevel -eq 1 )
                {
                Approve-PASRequest -RequestID $RequestID -Reason "Approve01 - $Reason"
                }                   
        }
        catch{
        Write-Host "An error occurred approver_lv1!" #>> C:\Users\adminips\Desktop\Approve_Outlook.log
        } 
        #Dong session ket noi CyberArk approver_lv1
        Close-PASSession
 
        #Doi trang thai message chua doc sang da doc
        $message.UnRead = $false
        $message.Save()  # Save changes
            #==================

        } else {
            Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
        }
 
 
         # Định nghĩa pattern PAS1 bạn muốn tìm kiếm
        $pattern = 'RE: PAS1_Notification:'
        # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
        if ($message_subject -match $pattern) {
            # Trim để loại bỏ khoảng trắng
            #$subject = $matches[1].Trim()

            Write-Host "subject name PAS1: " $message_subject
            #==================
 
            $message_body = $message.Body

 
            # Định nghĩa pattern bạn muốn tìm kiếm
            $pattern = 'Safe:'
            # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
            if ($message_body -match "$pattern\s*([^`r?`n]*)") {
                # Trim để loại bỏ khoảng trắng
                    $Safe = $matches[1].Trim()     
                } else {
                Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
                }
             Write-Host "SafeName: " $Safe
 
        # Định nghĩa pattern bạn muốn tìm kiếm
        $pattern = 'Request Id:'
        # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
        if ($message_body -match "$pattern\s*([^`r?`n]*)") {
            # Trim để loại bỏ khoảng trắng
            $RequestID = $matches[1].Trim()            
        } else {
            Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
        }
        Write-Host "RequestID: " $RequestID
 
        # Định nghĩa pattern bạn muốn tìm kiếm
        $pattern = 'OK'
        # Sử dụng regex để tìm giá trị ngay sau pattern
        if ($message_body -match $pattern) {   
            $Reason=$message.SenderName + " :OK"
        } else {
            $Reason="Not Confirm"
        }
        Write-Host "Reason: " $Reason
        $RequestID = $Safe + "_" + $RequestID
 
        #Approve Lv02 request tren CyberArk
        #Import file Cred va dang nhap CyberArk
        $cred = Import-Clixml -Path "C:\Users\adminips\Desktop\cred_Apr02.xml"
        New-PASSession -Credential $cred -BaseURI https://pas1.abbank.vn/PasswordVault -type CyberArk -SkipCertificateCheck
        #$RequestID = "Security_62"
 
        try {
            $PASRequestDetail = Get-PASRequestDetail -RequestType IncomingRequests -RequestID $RequestID
            if ($PASRequestDetail.CurrentConfirmationLevel -eq 2)
                {
                Approve-PASRequest -RequestID $RequestID -Reason "Approve02 - $Reason"
                } 
            }
        catch{
        Write-Host "An error occurred approver_lv2!" #>> C:\Users\adminips\Desktop\Approve_Outlook.log
        }           
        #Dong session ket noi CyberArk approver_lv2
        Close-PASSession
 
 
        #Approve Lv01 request tren CyberArk
        #Import file Cred va dang nhap CyberArk
        $cred = Import-Clixml -Path "C:\Users\adminips\Desktop\cred_Apr01.xml"
        New-PASSession -Credential $cred -BaseURI https://pas1.abbank.vn/PasswordVault -type CyberArk -SkipCertificateCheck
        #$RequestID = "ADMIN_24"
        #Get-PASRequest -RequestType IncomingRequests -OnlyWaiting $true -Expired $false
 
        try {
            $PASRequestDetail = Get-PASRequestDetail -RequestType IncomingRequests -RequestID $RequestID
            if ($PASRequestDetail.CurrentConfirmationLevel -eq 1 )
                {
                Approve-PASRequest -RequestID $RequestID -Reason "Approve01 - $Reason"
                }                   
        }
        catch{
        Write-Host "An error occurred approver_lv1!" #>> C:\Users\adminips\Desktop\Approve_Outlook.log
        } 
        #Dong session ket noi CyberArk approver_lv1
        Close-PASSession
        #Doi trang thai message chua doc sang da doc
        $message.UnRead = $false
        $message.Save()  # Save changes
            #==================
        } else {
            Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
        }
 
 
                # Định nghĩa pattern PAS6 bạn muốn tìm kiếm
        $pattern = 'RE: PAS6_Notification:'
        # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
        if ($message_subject -match $pattern) {
            # Trim để loại bỏ khoảng trắng
            #$subject = $matches[1].Trim()

            Write-Host "subject name PAS6: " $message_subject
            #==================
 
            $message_body = $message.Body

 
            # Định nghĩa pattern bạn muốn tìm kiếm
            $pattern = 'Safe:'
            # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
            if ($message_body -match "$pattern\s*([^`r?`n]*)") {
                # Trim để loại bỏ khoảng trắng
                    $Safe = $matches[1].Trim()     
                } else {
                Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
                }
             Write-Host "SafeName: " $Safe
 
        # Định nghĩa pattern bạn muốn tìm kiếm
        $pattern = 'Request Id:'
        # Sử dụng regex để tìm giá trị ngay sau pattern toi ky tu xuong dong
        if ($message_body -match "$pattern\s*([^`r?`n]*)") {
            # Trim để loại bỏ khoảng trắng
            $RequestID = $matches[1].Trim()            
        } else {
            Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
        }
        Write-Host "RequestID: " $RequestID
 
        # Định nghĩa pattern bạn muốn tìm kiếm
        $pattern = 'OK'
        # Sử dụng regex để tìm giá trị ngay sau pattern
        if ($message_body -match $pattern) {   
            $Reason=$message.SenderName + " :OK"
        } else {
            $Reason="Not Confirm"
        }
        Write-Host "Reason: " $Reason
        $RequestID = $Safe + "_" + $RequestID
 
        #Approve Lv02 request tren CyberArk
        #Import file Cred va dang nhap CyberArk
        $cred = Import-Clixml -Path "C:\Users\adminips\Desktop\cred_Apr02.xml"
        New-PASSession -Credential $cred -BaseURI https://pas6.abbank.vn/PasswordVault -type CyberArk -SkipCertificateCheck
        #$RequestID = "Security_62"
 
        try {
            $PASRequestDetail = Get-PASRequestDetail -RequestType IncomingRequests -RequestID $RequestID
            if ($PASRequestDetail.CurrentConfirmationLevel -eq 2)
                {
                Approve-PASRequest -RequestID $RequestID -Reason "Approve02 - $Reason"
                } 
            }
        catch{
        Write-Host "An error occurred approver_lv2!" #>> C:\Users\adminips\Desktop\Approve_Outlook.log
        }           
        #Dong session ket noi CyberArk approver_lv2
        Close-PASSession
 
 
        #Approve Lv01 request tren CyberArk
        #Import file Cred va dang nhap CyberArk
        $cred = Import-Clixml -Path "C:\Users\adminips\Desktop\cred_Apr01.xml"
        New-PASSession -Credential $cred -BaseURI https://pas6.abbank.vn/PasswordVault -type CyberArk -SkipCertificateCheck
        #$RequestID = "ADMIN_24"
        #Get-PASRequest -RequestType IncomingRequests -OnlyWaiting $true -Expired $false
 
        try {
            $PASRequestDetail = Get-PASRequestDetail -RequestType IncomingRequests -RequestID $RequestID
            if ($PASRequestDetail.CurrentConfirmationLevel -eq 1 )
                {
                Approve-PASRequest -RequestID $RequestID -Reason "Approve01 - $Reason"
                }                   
        }
        catch{
        Write-Host "An error occurred approver_lv1!" #>> C:\Users\adminips\Desktop\Approve_Outlook.log
        } 
        #Dong session ket noi CyberArk approver_lv1
        Close-PASSession
        #Doi trang thai message chua doc sang da doc
        $message.UnRead = $false
        $message.Save()  # Save changes
            #==================
        } else {
            Write-Host "Không tìm thấy giá trị sau chuỗi mẫu."
        }
 
 
        
 
        $counter++
    }
    # Giới hạn số email đọc, ví dụ đọc 20 email
    if ($counter -ge 20) { break }
    }
 
Start-Sleep -Seconds 120
#Write-Output "Start: $(Get-Date)" >> C:\Users\adminips\Desktop\Approve_Outlook.log
}