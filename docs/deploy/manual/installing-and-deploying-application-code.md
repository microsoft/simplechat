---

layout: page

title: "Installing and deploying the application code"
description: "Manual setup reference for installing and deploying the application code."

section: "Deploy & Operate"

permalink: /deploy/manual/installing-and-deploying-application-code/

---



[Back to manual setup hub]({{ '/setup_instructions_manual/' | relative_url }})






Deploy the application code from your local repository to the Azure App Service.



### Build the modern UI

The modern UI is a React app in `application/v2_ui`. Build it before every native Python deployment, including upgrades. The build writes its files to `application/single_app/static/v2`, so they are deployed together with the rest of `application/single_app`. The build output is not stored in the repository.

Container deployments (`azd`, Bicep, Terraform and the Azure CLI deployer) build the modern UI as part of the image, so they do not need this step.

1. Install [Node.js](https://nodejs.org/) on the computer you deploy from. The container image builds with Node.js 24, so use that version if you can.

2. From the root of the repository, install the packages and build:

   ```bash
   npm --prefix application/v2_ui ci
   npm --prefix application/v2_ui run build
   ```

3. Check that `application/single_app/static/v2/index.html` exists.

4. Deploy `application/single_app` with one of the methods below.

After the deployment, open the account menu and select **Switch to modern UI** to confirm that it opens. Administrators choose which interfaces are available in Admin Settings, under **Appearance**.



### Deploying via VS Code (Recommended for Simplicity)



1. **Ensure Azure Extensions are Installed**: You need the **Azure Tools Extension Pack** and the **Azure App Service** extension in VS Code.

2. **Sign In to Azure**: Use the Azure extension to sign in to your Azure account.

3. **Deploy**:

   - In the VS Code Activity Bar, click the Azure icon.

   - Expand **App Service**, find your subscription and the App Service instance you created.

   - **Right-click** on the App Service name.

   - Select **Deploy to Web App...**.

    - Browse and select the `application/single_app` folder from the repository.

   - VS Code will prompt to confirm the deployment, potentially warning about overwriting existing content. Click **Deploy**.

   - Make sure your requirements.txt file is up-to-date before deploying. The deployment process (SCM_DO_BUILD_DURING_DEPLOYMENT=true) will use this file to install dependencies on the App Service.

   - Monitor the deployment progress in the VS Code Output window.



### Deploying via Azure CLI (Zip Deploy)



This method involves creating a zip file of the application code and uploading it using the Azure CLI. Refer to the official documentation for detailed steps: [Quickstart: Deploy a Python web app to Azure App Service](https://www.google.com/url?sa=E&q=https://learn.microsoft.com/en-us/azure/app-service/quickstart-python?tabs=flask%2Cwindows%2Cazure-cli%2Czip-deploy%2Cdeploy-instructions-azportal%2Cterminal-bash%2Cdeploy-instructions-zip-azcli).



**Key Steps:**



1. **Create the ZIP file**:



    - Navigate into `application/single_app` in your terminal.

   - Create a zip file containing **only** the necessary application files and folders. **Crucially, zip the contents, not the parent folder itself.**

   - **Include**:

     - static/ folder, including the `static/v2` folder created when you [build the modern UI](#build-the-modern-ui)

     - templates/ folder

     - requirements.txt file

     - All Python files (*.py) at the root level (e.g., app.py, utils.py, etc.).

     - Any other necessary support files or directories at the root level.

   - **Exclude**:

     - .git/ folder and .gitignore

     - .vscode/ folder

     - __pycache__/ directories

     - .env, example.env (environment variables are set in App Settings)

     - .deployment, Dockerfile, .dockerignore (unless specifically using Docker deployment)

     - README.md, LICENSE, .DS_Store, etc.

     - Any local virtual environment folders (e.g., .venv, env).



   ![alt text]({{ '/images/files_to_zip.png' | relative_url }})



   ![alt text]({{ '/images/zip_the_files.png' | relative_url }})



   **Ensure SCM_DO_BUILD_DURING_DEPLOYMENT is Set**: Verify this application setting is true in your App Service configuration to ensure dependencies are installed from requirements.txt during deployment.



2. **Deploy using Azure CLI**:



   ```

   az login # Sign in if you haven't already

   az account set --subscription "<Your-Subscription-ID>"

   

   az webapp deploy --resource-group <Your-Resource-Group-Name> --name <Your-App-Service-Name> --src-path ../deployment.zip --type zip

   ```
