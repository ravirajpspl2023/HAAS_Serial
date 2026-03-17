from smb.SMBConnection import SMBConnection

conn = SMBConnection('haas', '123456', 'MyPC', 'HAASCNC', use_ntlm_v2=True)
if conn.connect('192.168.0.2', 445):
    # List all files/folders in the root of the 'Data' share
    files = conn.listPath('Data', '/')
    for file in files:
        print(f"Found: {file.filename}")

    # with open('1--12R1--S1.tap', 'wb') as f:
    #     conn.retrieveFile('Data', '/1--12R1--S1.tap', f)

    conn.close()