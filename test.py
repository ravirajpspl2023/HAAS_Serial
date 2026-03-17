import requests
import ftplib

mtconnect_url = "http://192.168.0.2:8082/current"
response = requests.get(mtconnect_url)

print(response)

ftp = ftplib.FTP('192.168.0.2')
ftp.login('haas', '123456')

with open('downloaded_program.nc', 'wb') as f:
    ftp.retrbinary('RETR /programs/O1234.nc', f.write)
    
ftp.quit()
print("Program downloaded!")