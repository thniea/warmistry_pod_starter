"""CLI utilities; never print the plaintext password to logs."""
import sys,getpass
from argon2 import PasswordHasher

def main():
    if len(sys.argv)>1 and sys.argv[1]=='hash-password':
        password=getpass.getpass('Admin password (at least 12 characters): ')
        if len(password)<12:raise SystemExit('Password too short')
        print(PasswordHasher().hash(password))
    else:
        raise SystemExit('Usage: python -m app.cli hash-password')

if __name__=='__main__':main()
